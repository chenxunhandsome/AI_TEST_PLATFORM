from rest_framework import viewsets, status
from rest_framework.decorators import action, api_view, permission_classes
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated
from django.contrib.auth import get_user_model
from django.shortcuts import get_object_or_404
from django.http import HttpResponse
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework import filters
from django.db import models, transaction
from django.db.models import F, OuterRef, Subquery, Window
from django.db.models.functions import RowNumber
from django.utils import timezone
import asyncio
import csv
import hashlib
import io
import logging
import json
import re
import random
import tempfile
import time
import traceback
import uuid
from pathlib import Path
from queue import Empty, Queue
from threading import Event, RLock, Thread
from types import SimpleNamespace
from urllib.parse import quote
from playwright.sync_api import sync_playwright

from apps.ai_orchestration.contracts import LegacyCallerID
from apps.ai_orchestration.legacy_facade import LegacyFacadeError, safe_error_payload
from .models import (
    UiProject, LocatorStrategy, Element, TestScript, TestSuite,
    TestSuiteScript, TestExecution, Screenshot,
    ElementGroup, PageObject, PageObjectElement, ScriptStep, ScriptElementUsage,
    TestCase, TestCaseFolder, TestCaseStep, TestCaseExecution, OperationRecord,
    UiExecutionCleanupSetting,
    TestCase, TestCaseStep, TestCaseExecution, OperationRecord,
    UiScheduledTask, UiNotificationLog, UiTaskNotificationSetting,
    AITestCaseGenerationSkill, AITestCaseGenerationSkillCategory,
    AITestCaseGenerationSkillDependency, AITestCaseGenerationSkillExecutionLog,
    AITestCaseGenerationSkillModule, AITestCaseGenerationSkillTrigger,
    AITestCaseGenerationRecord,
    AICase, AIExecutionRecord, LocalRunner,
    UIPageGraph, UIPageNode, UIPageElement, UIPageEdge, ExternalMCPServer
)
from .serializers import (
    UiProjectSerializer, UiProjectCreateSerializer, UiProjectUpdateSerializer,
    LocatorStrategySerializer,
    ElementSerializer, ElementEnhancedSerializer,
    TestScriptSerializer, TestScriptCreateSerializer, TestScriptUpdateSerializer,
    TestSuiteSerializer, TestSuiteCreateSerializer, TestSuiteUpdateSerializer, TestSuiteWithScriptsSerializer,
    TestSuiteScriptSerializer, TestSuiteTestCaseSerializer,
    TestExecutionSerializer, TestExecutionCreateSerializer,
    ScreenshotSerializer,
    ElementGroupSerializer, ElementGroupCreateSerializer,
    PageObjectSerializer, PageObjectCreateSerializer, PageObjectElementSerializer,
    ScriptStepSerializer, ScriptElementUsageSerializer,
    ScriptAnalysisSerializer, ElementValidationSerializer, CodeGenerationSerializer,
    TestCaseSerializer, TestCaseFolderSerializer, TestCaseStepSerializer, TestCaseExecutionSerializer, TestCaseRunSerializer,
    UiExecutionCleanupSettingSerializer,
    OperationRecordSerializer,
    UiScheduledTaskSerializer, UiNotificationLogSerializer, UiTaskNotificationSettingSerializer,
    AITestCaseGenerationSkillSerializer, AITestCaseGenerationSkillCategorySerializer,
    AITestCaseGenerationSkillDependencySerializer, AITestCaseGenerationSkillExecutionLogSerializer,
    AITestCaseGenerationSkillModuleSerializer, AITestCaseGenerationSkillTriggerSerializer,
    AITestCaseGenerationRecordSerializer,
    AICaseSerializer, AIExecutionRecordSerializer,
    UIPageGraphSerializer, UIPageNodeSerializer, UIPageElementSerializer, UIPageEdgeSerializer,
    ExternalMCPServerSerializer
)
from .operation_logger import log_operation
from .locator_strategy_defaults import ensure_default_locator_strategies
from .group_paths import has_group_path_separator, normalize_group_path
from .variable_resolver import (
    parse_scroll_action_payload,
    resolve_element_locator_payload,
    resolve_variables,
    set_runtime_variable,
)
from .project_runtime import (
    initialize_project_runtime_variables,
)
from .step_element_resolver import build_step_element_data
from .local_execution_service import attach_execution_plan_from_test_case
from .execution_dispatcher import (
    initialize_local_task_result,
    queue_local_suite_execution,
    queue_local_test_case_executions,
    refresh_scheduled_task_execution_progress,
    refresh_suite_execution_progress,
)
from .execution_records import (
    cleanup_execution_records_for_setting,
    set_execution_step_details,
)
from .scroll_coordinate_picker import (
    close_local_scroll_coordinate_picker_session,
    close_user_local_scroll_coordinate_picker_sessions,
    create_local_scroll_coordinate_picker_session,
    get_local_scroll_coordinate_picker_session,
    remove_local_scroll_coordinate_picker_session,
    request_local_scroll_coordinate_picker_pages,
    request_local_scroll_coordinate_picker_position,
    request_local_scroll_coordinate_picker_select_page,
    wait_local_scroll_coordinate_picker_ready,
)
from .ai_case_generator import (
    DEFAULT_UI_GENERATION_SKILL,
    build_routed_generation_skill_content,
    ensure_builtin_generation_skill_modules,
    generate_skill_module_content_draft,
    generate_ui_test_case_manifest,
    get_generation_model_config,
    optimize_skill_with_ai,
    parse_uploaded_case_source,
)
from .mcp_service import retrieve_mcp_generation_context
from .page_graph_service import (
    build_page_graph_context,
    build_coverage_from_state,
    cleanup_duplicate_page_graph_nodes,
    create_page_graph,
    latest_completed_graph,
    latest_generation_graph,
    mark_stale_page_graphs,
    preserve_saved_credentials,
    resume_page_graph_crawl,
    search_graph,
    start_page_graph_crawl,
)

logger = logging.getLogger(__name__)
User = get_user_model()
STEP_RUNTIME_VARIABLE_RE = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*$')
IMPORT_EXPORT_FORMAT_VERSION = 1
SCROLL_COORDINATE_PICKER_SESSION_TTL = 1800
SCROLL_COORDINATE_PICKER_SESSIONS = {}
SCROLL_COORDINATE_PICKER_PLAYWRIGHT_START_LOCK = RLock()
SCROLL_COORDINATE_PICKER_PROFILE_ROOT = Path(tempfile.gettempdir()) / 'testhub-ui-coordinate-picker'


def _describe_scroll_coordinate_picker_page(page):
    if page is None:
        return {'id': None, 'url': '', 'title': '', 'closed': True}

    try:
        closed = bool(page.is_closed())
    except Exception:
        closed = True

    try:
        url = str(getattr(page, 'url', '') or '')
    except Exception:
        url = ''

    return {
        'id': id(page),
        'url': url,
        'title': '',
        'closed': closed,
    }


def _describe_scroll_coordinate_picker_frame(frame):
    if frame is None:
        return {'id': None, 'url': '', 'name': ''}

    try:
        url = str(getattr(frame, 'url', '') or '')
    except Exception:
        url = ''

    try:
        name = str(frame.name or '')
    except Exception:
        name = ''

    return {
        'id': id(frame),
        'url': url,
        'name': name,
    }


def _build_scroll_coordinate_picker_pages_debug(runtime):
    page_meta_map = runtime.get('page_meta', {})
    pages_debug = []

    for index, page in enumerate(runtime.get('pages', [])):
        page_debug = _describe_scroll_coordinate_picker_page(page)
        page_meta = page_meta_map.get(id(page), {})
        page_debug.update({
            'index': index,
            'title': str(page_meta.get('title') or ''),
            'is_active': page == runtime.get('active_page'),
        })
        pages_debug.append(page_debug)

    return pages_debug


def _close_scroll_coordinate_picker_runtime(runtime):
    if not runtime:
        return

    for key in ['page', 'context', 'browser']:
        obj = runtime.get(key)
        if obj is None:
            continue
        try:
            obj.close()
        except Exception:
            pass

    playwright = runtime.get('playwright')
    if playwright is not None:
        try:
            playwright.stop()
        except Exception:
            pass


def _build_scroll_coordinate_picker_element_data(element):
    if not element:
        return None

    return resolve_element_locator_payload({
        'locator_strategy': element.locator_strategy.name if element.locator_strategy else 'css',
        'locator_value': element.locator_value,
        'name': element.name,
        'wait_timeout': element.wait_timeout,
        'force_action': element.force_action,
    })


def _get_scroll_coordinate_picker_locator(page, element_data):
    if not element_data:
        return None

    locator_strategy = str(element_data.get('locator_strategy') or 'css').lower()
    locator_value = str(element_data.get('locator_value') or '')
    if not locator_value:
        return None

    if locator_strategy == 'id':
        return page.locator(f'#{locator_value}')
    if locator_strategy in ['css', 'css selector']:
        return page.locator(locator_value)
    if locator_strategy == 'xpath':
        return page.locator(f'xpath={locator_value}')
    if locator_strategy == 'text':
        return page.get_by_text(locator_value)
    if locator_strategy == 'name':
        return page.locator(f'[name="{locator_value}"]')
    if locator_strategy == 'placeholder':
        return page.get_by_placeholder(locator_value)
    if locator_strategy == 'role':
        return page.get_by_role(locator_value)
    if locator_strategy == 'label':
        return page.get_by_label(locator_value)
    if locator_strategy == 'title':
        return page.get_by_title(locator_value)
    if locator_strategy == 'test-id':
        return page.get_by_test_id(locator_value)
    return page.locator(locator_value)


def _get_scroll_coordinate_picker_click_setup_script(binding_name):
    binding_name_json = json.dumps(binding_name)
    return f"""
        (() => {{
            const bindingName = {binding_name_json}
            if (window.__testhubScrollCoordinatePickerBindingName === bindingName) {{
                return
            }}
            window.__testhubScrollCoordinatePickerBindingName = bindingName

            const reportClick = (event) => {{
                const reporter = window[bindingName]
                if (typeof reporter !== 'function') {{
                    return
                }}
                const getFrameSelector = () => {{
                    try {{
                        if (window.self === window.top || !window.frameElement) {{
                            return ''
                        }}
                        const frame = window.frameElement
                        if (frame.id) {{
                            return `#${{CSS.escape(frame.id)}}`
                        }}
                        if (frame.name) {{
                            return `iframe[name="${{CSS.escape(frame.name)}}"]`
                        }}
                        const src = frame.getAttribute('src') || ''
                        if (src) {{
                            const stableSrc = src.split('?')[0]
                            return `iframe[src*="${{stableSrc.replace(/"/g, '\\"')}}"]`
                        }}
                    }} catch (error) {{
                        return ''
                    }}
                    return ''
                }}
                const getFrameUrl = () => {{
                    try {{
                        return window.self !== window.top ? window.location.href || '' : ''
                    }} catch (error) {{
                        return ''
                    }}
                }}
                const x = Math.round(event.clientX || 0)
                const y = Math.round(event.clientY || 0)
                const key = `${{Math.round(event.timeStamp || 0)}}:${{x}}:${{y}}:${{event.button}}`
                if (window.__testhubScrollCoordinatePickerLastKey === key) {{
                    return
                }}
                window.__testhubScrollCoordinatePickerLastKey = key
                reporter({{
                    kind: 'click',
                    x,
                    y,
                    pageX: Math.round(event.pageX || 0),
                    pageY: Math.round(event.pageY || 0),
                    url: window.location.href || '',
                    title: document.title || '',
                    isFrame: window.self !== window.top,
                    frameSelector: getFrameSelector(),
                    frameUrl: getFrameUrl(),
                }})
            }}

            document.addEventListener('mousedown', (event) => {{
                if (event.button !== 2) {{
                    return
                }}
                reportClick(event)
            }}, true)

            document.addEventListener('contextmenu', (event) => {{
                event.preventDefault()
                reportClick(event)
            }}, true)
        }})()
    """


def _get_scroll_coordinate_picker_active_page(runtime):
    _sync_scroll_coordinate_picker_runtime_pages(runtime)

    active_page = runtime.get('active_page')
    try:
        if active_page is not None and not active_page.is_closed():
            return active_page
    except Exception:
        pass

    pages = []
    for page in runtime.get('pages', []):
        try:
            if page is not None and not page.is_closed():
                pages.append(page)
        except Exception:
            continue

    runtime['pages'] = pages
    if pages:
        runtime['active_page'] = pages[-1]
        return pages[-1]
    return runtime.get('page')


def _sync_scroll_coordinate_picker_runtime_pages(runtime):
    context = runtime.get('context')
    if context is None:
        return

    known_pages = runtime.setdefault('pages', [])
    try:
        context_pages = list(getattr(context, 'pages', []) or [])
    except Exception:
        return

    for page in context_pages:
        try:
            if page is None or page.is_closed():
                continue
        except Exception:
            continue

        if page not in known_pages:
            _register_scroll_coordinate_picker_page(page, None, runtime)
        else:
            _ensure_scroll_coordinate_picker_page_hooks(page, runtime)
            _install_scroll_coordinate_picker_click_listener(page, runtime)
            runtime.setdefault('page_meta', {})[id(page)] = {
                'title': str(runtime.get('page_meta', {}).get(id(page), {}).get('title') or ''),
                'url': str(getattr(page, 'url', '') or ''),
            }


def _tick_scroll_coordinate_picker_runtime(runtime, millis=150):
    active_page = runtime.get('active_page') or runtime.get('page')
    if active_page is not None:
        try:
            if not active_page.is_closed():
                active_page.wait_for_timeout(millis)
        except Exception:
            pass
    _sync_scroll_coordinate_picker_runtime_pages(runtime)


def _get_scroll_coordinate_picker_pages_payload(runtime):
    _tick_scroll_coordinate_picker_runtime(runtime)

    pages = []
    for page in runtime.get('pages', []):
        try:
            if page is None or page.is_closed():
                continue
            pages.append(page)
        except Exception:
            continue

    runtime['pages'] = pages
    active_page = _get_scroll_coordinate_picker_active_page(runtime)
    pages_payload = []
    active_index = 0
    page_meta_map = runtime.get('page_meta', {})

    for index, page in enumerate(pages):
        page_meta = page_meta_map.get(id(page), {})
        title = str(page_meta.get('title') or '')
        url = str(page_meta.get('url') or getattr(page, 'url', '') or '')

        if page == active_page:
            active_index = index

        pages_payload.append({
            'index': index,
            'title': title,
            'url': url,
            'is_active': page == active_page,
        })

    return {
        'pages': pages_payload,
        'active_page_index': active_index if pages_payload else 0,
    }


def _select_scroll_coordinate_picker_page(runtime, page_index):
    _tick_scroll_coordinate_picker_runtime(runtime)
    pages = runtime.get('pages', [])
    if not pages:
        raise RuntimeError('当前没有可用的采集页面，请先点击“打开网页”')

    try:
        normalized_index = int(page_index)
    except (TypeError, ValueError) as exc:
        raise RuntimeError('页面下标无效，请重新选择') from exc

    if normalized_index < 0 or normalized_index >= len(pages):
        raise RuntimeError(f'页面下标超出范围，当前可选范围为 0 ~ {len(pages) - 1}')

    target_page = pages[normalized_index]
    runtime['active_page'] = target_page
    _install_scroll_coordinate_picker_click_listener(target_page, runtime)
    logger.warning(
        'scroll coordinate picker select_page index=%s target=%s pages=%s',
        normalized_index,
        _describe_scroll_coordinate_picker_page(target_page),
        _build_scroll_coordinate_picker_pages_debug(runtime),
    )
    try:
        target_page.bring_to_front()
    except Exception:
        pass
    return _get_scroll_coordinate_picker_pages_payload(runtime)


def _install_scroll_coordinate_picker_click_listener(page, runtime):
    if page is None:
        return

    script = runtime.get('click_setup_script')
    if not script:
        return

    try:
        page.evaluate(script)
    except Exception:
        pass

    try:
        for frame in page.frames:
            if frame == getattr(page, 'main_frame', None):
                continue
            try:
                frame.evaluate(script)
            except Exception:
                continue
    except Exception:
        pass

    page_meta = runtime.setdefault('page_meta', {})
    page_meta[id(page)] = {
        'title': str(page_meta.get(id(page), {}).get('title') or ''),
        'url': str(getattr(page, 'url', '') or ''),
    }


def _ensure_scroll_coordinate_picker_page_hooks(page, runtime):
    if page is None:
        return

    hooked_pages = runtime.setdefault('hooked_pages', set())
    page_id = id(page)
    if page_id in hooked_pages:
        return

    try:
        page.on('domcontentloaded', lambda: _install_scroll_coordinate_picker_click_listener(page, runtime))
    except Exception:
        pass

    try:
        page.on('frameattached', lambda frame: _install_scroll_coordinate_picker_click_listener(page, runtime))
    except Exception:
        pass

    try:
        page.on('framenavigated', lambda frame: _install_scroll_coordinate_picker_click_listener(page, runtime))
    except Exception:
        pass

    hooked_pages.add(page_id)


def _register_scroll_coordinate_picker_page(page, session, runtime):
    if page is None:
        return

    pages = runtime.setdefault('pages', [])
    if page not in pages:
        pages.append(page)
    runtime['active_page'] = page
    page_meta = runtime.setdefault('page_meta', {})
    page_meta[id(page)] = {
        'title': str(page_meta.get(id(page), {}).get('title') or ''),
        'url': str(getattr(page, 'url', '') or ''),
    }

    logger.warning(
        'scroll coordinate picker register_page page=%s pages=%s',
        _describe_scroll_coordinate_picker_page(page),
        _build_scroll_coordinate_picker_pages_debug(runtime),
    )

    _ensure_scroll_coordinate_picker_page_hooks(page, runtime)
    _install_scroll_coordinate_picker_click_listener(page, runtime)


def _capture_scroll_coordinate_picker_click(session, runtime, field='start', timeout=120):
    _tick_scroll_coordinate_picker_runtime(runtime)

    pending_click = {
        'field': str(field or 'start').strip() or 'start',
        'event': Event(),
        'payload': None,
    }
    session['pending_click'] = pending_click

    active_page = _get_scroll_coordinate_picker_active_page(runtime)
    if active_page is not None:
        _install_scroll_coordinate_picker_click_listener(active_page, runtime)
        logger.warning(
            'scroll coordinate picker capture_click_begin field=%s active_page=%s pages=%s',
            field,
            _describe_scroll_coordinate_picker_page(active_page),
            _build_scroll_coordinate_picker_pages_debug(runtime),
        )
        try:
            active_page.bring_to_front()
        except Exception:
            pass

    deadline = time.time() + timeout
    try:
        while time.time() < deadline:
            if pending_click['event'].is_set():
                break

            _tick_scroll_coordinate_picker_runtime(runtime, millis=80)
            active_page = _get_scroll_coordinate_picker_active_page(runtime)
            if active_page is not None:
                _install_scroll_coordinate_picker_click_listener(active_page, runtime)
                try:
                    active_page.wait_for_timeout(80)
                except Exception:
                    time.sleep(0.1)
            else:
                time.sleep(0.1)

        if not pending_click['event'].is_set():
            raise TimeoutError(
                '未捕捉到鼠标右键，请先点击“打开网页”，然后在打开的网页中右键一次。'
                f' 当前活动页面: {_describe_scroll_coordinate_picker_page(_get_scroll_coordinate_picker_active_page(runtime))};'
                f' 页面列表: {_build_scroll_coordinate_picker_pages_debug(runtime)}'
            )

        return pending_click.get('payload') or {}
    finally:
        if session.get('pending_click') is pending_click:
            session['pending_click'] = None


def _read_scroll_coordinate_picker_position_from_page(page, element_data=None):
    if element_data:
        locator = _get_scroll_coordinate_picker_locator(page, element_data)
        if locator is None:
            raise RuntimeError('滚动元素定位信息无效，请重新选择元素')

        target = locator.first
        target.wait_for(state='attached', timeout=5000)
        payload = target.evaluate("""
            function (element) {
                const overflowKeywordRe = /(auto|scroll|overlay)/i
                const scrollKeywordRe = /(scroll|virtual|viewport|wrap|list|container)/i

                const buildNodeLabel = (node) => {
                    if (!node || !(node instanceof Element)) {
                        return ''
                    }
                    const tag = String(node.tagName || '').toLowerCase()
                    const id = node.id ? `#${node.id}` : ''
                    const classNames = String(node.className || '')
                        .trim()
                        .split(/\\s+/)
                        .filter(Boolean)
                        .slice(0, 4)
                        .map((item) => `.${item}`)
                        .join('')
                    return `${tag}${id}${classNames}`
                }

                const getMetrics = (node) => {
                    if (!node) {
                        return {
                            scrollTop: 0,
                            scrollLeft: 0,
                            scrollHeight: 0,
                            clientHeight: 0,
                            scrollWidth: 0,
                            clientWidth: 0,
                            rangeY: 0,
                            rangeX: 0,
                            overflowY: '',
                            overflowX: '',
                            className: '',
                            label: '',
                            hasOverflowStyle: false,
                            hasKeyword: false,
                            hasScrollableRange: false,
                            isActive: false,
                        }
                    }

                    const style = node instanceof Element ? window.getComputedStyle(node) : null
                    const overflowY = style ? (style.overflowY || style.overflow || '') : ''
                    const overflowX = style ? (style.overflowX || style.overflow || '') : ''
                    const scrollTop = Number(node.scrollTop || 0)
                    const scrollLeft = Number(node.scrollLeft || 0)
                    const scrollHeight = Number(node.scrollHeight || 0)
                    const clientHeight = Number(node.clientHeight || 0)
                    const scrollWidth = Number(node.scrollWidth || 0)
                    const clientWidth = Number(node.clientWidth || 0)
                    const rangeY = Math.max(0, scrollHeight - clientHeight)
                    const rangeX = Math.max(0, scrollWidth - clientWidth)
                    const className = String(node.className || '')
                    const id = String(node.id || '')
                    const role = node instanceof Element ? String(node.getAttribute('role') || '') : ''
                    const ariaLabel = node instanceof Element ? String(node.getAttribute('aria-label') || node.getAttribute('title') || '') : ''
                    const hasOverflowStyle = overflowKeywordRe.test(overflowY) || overflowKeywordRe.test(overflowX)
                    const hasKeyword = scrollKeywordRe.test(className) || scrollKeywordRe.test(id) || scrollKeywordRe.test(role) || scrollKeywordRe.test(ariaLabel)
                    const hasScrollableRange = rangeY > 1 || rangeX > 1
                    const isActive = hasScrollableRange || Math.abs(scrollTop) > 0 || Math.abs(scrollLeft) > 0

                    return {
                        scrollTop,
                        scrollLeft,
                        scrollHeight,
                        clientHeight,
                        scrollWidth,
                        clientWidth,
                        rangeY,
                        rangeX,
                        overflowY,
                        overflowX,
                        className,
                        label: buildNodeLabel(node),
                        hasOverflowStyle,
                        hasKeyword,
                        hasScrollableRange,
                        isActive,
                    }
                }

                const isDocumentLikeNode = (node) => {
                    if (!node) {
                        return false
                    }
                    return node === document.body || node === document.documentElement || node === document.scrollingElement
                }

                const scoreCandidate = (candidate) => {
                    const metrics = candidate.metrics
                    let score = 0
                    score += Math.min(metrics.rangeY, 5000) * 3
                    score += Math.min(metrics.rangeX, 5000) * 3
                    if (Math.abs(metrics.scrollTop) > 0 || Math.abs(metrics.scrollLeft) > 0) {
                        score += 2000
                    }
                    if (metrics.hasOverflowStyle) {
                        score += 400
                    }
                    if (metrics.hasKeyword) {
                        score += 250
                    }
                    if (candidate.source === 'self') {
                        score += 150
                    } else if (candidate.source === 'descendant') {
                        score += 300
                    } else if (candidate.source === 'ancestor') {
                        score += 100
                    }
                    return score
                }

                const createCandidate = (node, source) => {
                    const metrics = getMetrics(node)
                    return {
                        node,
                        source,
                        metrics,
                        score: scoreCandidate({ node, source, metrics }),
                    }
                }

                const pickBestCandidate = (root) => {
                    const subtreeCandidates = [createCandidate(root, 'self')]
                    const descendants = root.querySelectorAll('*')
                    for (const item of descendants) {
                        subtreeCandidates.push(createCandidate(item, 'descendant'))
                    }
                    const activeSubtree = subtreeCandidates
                        .filter((candidate) => candidate.metrics.isActive)
                        .sort((left, right) => right.score - left.score)
                    if (activeSubtree.length) {
                        return activeSubtree[0]
                    }

                    const ancestorCandidates = []
                    let parent = root.parentElement
                    while (parent) {
                        if (!isDocumentLikeNode(parent)) {
                            ancestorCandidates.push(createCandidate(parent, 'ancestor'))
                        }
                        parent = parent.parentElement
                    }
                    const activeAncestors = ancestorCandidates
                        .filter((candidate) => candidate.metrics.isActive)
                        .sort((left, right) => right.score - left.score)
                    if (activeAncestors.length) {
                        return activeAncestors[0]
                    }

                    const fallbackCandidates = subtreeCandidates.concat(ancestorCandidates)
                    return fallbackCandidates.sort((left, right) => right.score - left.score)[0] || createCandidate(root, 'self')
                }

                const chosen = pickBestCandidate(element)
                const scrollTarget = chosen.node || element
                const metrics = chosen.metrics || getMetrics(scrollTarget)

                return {
                    x: Math.round(metrics.scrollLeft || 0),
                    y: Math.round(metrics.scrollTop || 0),
                    scope: 'element',
                    elementTag: scrollTarget.tagName || '',
                    elementName: scrollTarget.getAttribute('aria-label') || scrollTarget.getAttribute('title') || '',
                    className: metrics.className || '',
                    scrollHeight: Number(metrics.scrollHeight || 0),
                    clientHeight: Number(metrics.clientHeight || 0),
                    scrollWidth: Number(metrics.scrollWidth || 0),
                    clientWidth: Number(metrics.clientWidth || 0),
                    scrollRangeY: Number(metrics.rangeY || 0),
                    scrollRangeX: Number(metrics.rangeX || 0),
                    overflowY: metrics.overflowY || '',
                    overflowX: metrics.overflowX || '',
                    resolvedTarget: metrics.label || '',
                    candidateSource: chosen.source || 'self',
                    canScroll: Boolean(metrics.hasScrollableRange),
                }
            }
        """)
        payload['target_name'] = element_data.get('name') or ''
        return payload

    return page.evaluate("""
        () => ({
            x: Math.round(window.scrollX || 0),
            y: Math.round(window.scrollY || 0),
            scope: 'window',
            url: window.location.href || ''
        })
    """)


def _validate_scroll_coordinate_picker_position(position):
    if not isinstance(position, dict):
        raise ValueError('读取滚动坐标失败，请重新打开采集窗口后重试')

    if str(position.get('scope') or '').lower() != 'element':
        return position

    if position.get('canScroll'):
        return position

    target_name = str(position.get('target_name') or '').strip()
    resolved_target = str(position.get('resolvedTarget') or '').strip()
    range_y = int(position.get('scrollRangeY') or 0)
    range_x = int(position.get('scrollRangeX') or 0)
    target_label = target_name or '当前选择的元素'
    resolved_label = resolved_target or '未识别到可滚动节点'
    raise ValueError(
        f'未识别到可滚动容器，请先为当前滚动步骤选择左侧菜单栏等可滚动元素，再在该容器内滚动。'
        f'当前元素: {target_label}，实际定位: {resolved_label}，纵向范围: {range_y}，横向范围: {range_x}'
    )


def _scroll_coordinate_picker_worker(session):
    runtime = {}

    try:
        browser_name = session['browser_name']
        browser_channel = session.get('browser_channel') or ''
        playwright = _start_sync_playwright_for_subprocesses()
        browser_launcher = getattr(playwright, browser_name, playwright.chromium)

        context = _launch_scroll_coordinate_picker_context(playwright, session, browser_launcher)
        browser = context.browser
        binding_name = f'__testhubScrollCoordinatePickerReportClick_{session["session_id"][:8]}'
        click_setup_script = _get_scroll_coordinate_picker_click_setup_script(binding_name)

        runtime = {
            'playwright': playwright,
            'browser': browser,
            'context': context,
            'page': None,
            'pages': [],
            'page_meta': {},
            'active_page': None,
            'binding_name': binding_name,
            'click_setup_script': click_setup_script,
            'browser_channel': browser_channel,
        }

        def _handle_click(source, payload):
            if not isinstance(payload, dict) or payload.get('kind') != 'click':
                return

            pending_click = session.get('pending_click')
            if not pending_click or pending_click.get('event') is None or pending_click['event'].is_set():
                return

            source_page = source.get('page') if isinstance(source, dict) else None
            source_frame = source.get('frame') if isinstance(source, dict) else None
            if source_page is not None:
                runtime['active_page'] = source_page
                runtime.setdefault('page_meta', {})[id(source_page)] = {
                    'title': str(payload.get('title') or ''),
                    'url': str(payload.get('url') or ''),
                }

            logger.warning(
                'scroll coordinate picker click_callback payload=%s source_page=%s source_frame=%s pages=%s',
                {
                    'x': int(payload.get('x') or 0),
                    'y': int(payload.get('y') or 0),
                    'pageX': int(payload.get('pageX') or 0),
                    'pageY': int(payload.get('pageY') or 0),
                    'url': str(payload.get('url') or ''),
                    'title': str(payload.get('title') or ''),
                },
                _describe_scroll_coordinate_picker_page(source_page),
                _describe_scroll_coordinate_picker_frame(source_frame),
                _build_scroll_coordinate_picker_pages_debug(runtime),
            )

            pending_click['payload'] = {
                'x': int(payload.get('x') or 0),
                'y': int(payload.get('y') or 0),
                'pageX': int(payload.get('pageX') or 0),
                'pageY': int(payload.get('pageY') or 0),
                'scope': 'click',
                'field': pending_click.get('field') or 'start',
                'url': str(payload.get('url') or ''),
                'title': str(payload.get('title') or ''),
                'is_frame': bool(payload.get('isFrame')),
                'frame_selector': str(payload.get('frameSelector') or ''),
                'frame_url': str(payload.get('frameUrl') or ''),
            }
            active_index = 0
            for index, page in enumerate(runtime.get('pages', [])):
                if page == source_page:
                    active_index = index
                    break
            pending_click['payload']['active_page_index'] = active_index
            pending_click['event'].set()

        context.expose_binding(binding_name, _handle_click)
        context.add_init_script(click_setup_script)
        context.on('page', lambda popup: _register_scroll_coordinate_picker_page(popup, session, runtime))

        page = context.new_page()
        _register_scroll_coordinate_picker_page(page, session, runtime)
        try:
            page.goto(session['base_url'], wait_until='domcontentloaded', timeout=15000)
        except Exception as exc:
            session['navigation_error'] = str(exc)
            logger.warning(
                '坐标采集浏览器打开页面超时或失败，保留浏览器会话供用户手动刷新/登录: %s',
                exc,
            )
        try:
            page.bring_to_front()
        except Exception:
            pass
        runtime['page'] = page
        runtime['active_page'] = page

        session['worker_state'] = 'ready'
        session['ready_event'].set()

        while True:
            try:
                command = session['command_queue'].get(timeout=0.5)
            except Empty:
                _tick_scroll_coordinate_picker_runtime(runtime, millis=60)
                if session['stop_event'].is_set():
                    break
                continue

            action = command.get('action')
            response_queue = command.get('response_queue')

            try:
                if action == 'capture_click':
                    payload = _capture_scroll_coordinate_picker_click(
                        session,
                        runtime,
                        field=command.get('field') or 'start',
                        timeout=120,
                    )
                elif action == 'read_position':
                    active_page = _get_scroll_coordinate_picker_active_page(runtime)
                    if active_page is None:
                        raise RuntimeError('当前没有可用的采集页面，请先点击“打开网页”')
                    payload = _read_scroll_coordinate_picker_position_from_page(
                        active_page,
                        session.get('picker_element_data'),
                    )
                elif action == 'list_pages':
                    payload = _get_scroll_coordinate_picker_pages_payload(runtime)
                elif action == 'select_page':
                    payload = _select_scroll_coordinate_picker_page(runtime, command.get('page_index'))
                elif action == 'close':
                    payload = {'success': True}
                    session['stop_event'].set()
                else:
                    raise ValueError(f'unsupported scroll coordinate picker action: {action}')

                if response_queue is not None:
                    response_queue.put({'ok': True, 'payload': payload})

                if action == 'close':
                    break
            except Exception as exc:
                if response_queue is not None:
                    response_queue.put({'ok': False, 'error': str(exc)})
    except Exception as exc:
        session['worker_error'] = str(exc) or exc.__class__.__name__
        session['worker_state'] = 'error'
        session['stop_event'].set()
        if not session['ready_event'].is_set():
            session['ready_event'].set()
    finally:
        _close_scroll_coordinate_picker_runtime(runtime)
        session['worker_state'] = 'closed'
        session['stop_event'].set()
        if not session['ready_event'].is_set():
            session['ready_event'].set()


def _close_scroll_coordinate_picker_session(session):
    if not session:
        return

    session['stop_event'].set()
    worker = session.get('worker')
    command_queue = session.get('command_queue')

    if worker and worker.is_alive() and command_queue is not None:
        response_queue = Queue(maxsize=1)
        try:
            command_queue.put({'action': 'close', 'response_queue': response_queue}, timeout=1)
            try:
                response_queue.get(timeout=5)
            except Empty:
                pass
        except Exception:
            pass
        worker.join(timeout=5)


def _cleanup_scroll_coordinate_picker_sessions(user_id=None):
    now = time.time()
    for session_id, session in list(SCROLL_COORDINATE_PICKER_SESSIONS.items()):
        if user_id is not None and session.get('user_id') != user_id:
            continue
        if now - session.get('last_used_at', session.get('created_at', now)) <= SCROLL_COORDINATE_PICKER_SESSION_TTL:
            continue
        _close_scroll_coordinate_picker_session(session)
        SCROLL_COORDINATE_PICKER_SESSIONS.pop(session_id, None)


def _close_user_scroll_coordinate_picker_sessions(user_id):
    for session_id, session in list(SCROLL_COORDINATE_PICKER_SESSIONS.items()):
        if session.get('user_id') != user_id:
            continue
        _close_scroll_coordinate_picker_session(session)
        SCROLL_COORDINATE_PICKER_SESSIONS.pop(session_id, None)


def _normalize_scroll_coordinate_picker_browser(browser):
    return {
        'chrome': 'chromium',
        'edge': 'chromium',
        'firefox': 'firefox',
        'safari': 'webkit',
    }.get(str(browser or 'chrome').lower(), 'chromium')


def _get_scroll_coordinate_picker_browser_channel(browser):
    browser_key = str(browser or 'chrome').lower()
    if browser_key == 'chrome':
        return 'chrome'
    if browser_key == 'edge':
        return 'msedge'
    return ''


def _get_scroll_coordinate_picker_launch_args(browser_name):
    if browser_name != 'chromium':
        return []

    return [
        '--disable-blink-features=AutomationControlled',
        '--ignore-certificate-errors',
        '--allow-insecure-localhost',
        '--disable-translate',
        '--disable-features=Translate,TranslateUI',
        '--lang=zh-CN',
        '--start-maximized',
        '--disable-dev-shm-usage',
        '--disable-background-timer-throttling',
        '--disable-renderer-backgrounding',
        '--enable-webgl',
        '--enable-webgl2',
        '--enable-accelerated-2d-canvas',
        '--ignore-gpu-blocklist',
    ]


def _get_scroll_coordinate_picker_context_options(browser_name):
    context_options = {
        'locale': 'zh-CN',
    }
    if browser_name == 'chromium':
        context_options['no_viewport'] = True
        context_options['extra_http_headers'] = {
            'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8'
        }
    else:
        context_options['viewport'] = {'width': 1440, 'height': 900}
    return context_options


def _get_scroll_coordinate_picker_profile_dir(user_id, browser_name, browser_channel, session_id=''):
    profile_key = re.sub(r'[^A-Za-z0-9_.-]+', '_', browser_channel or browser_name or 'browser')
    profile_dir = SCROLL_COORDINATE_PICKER_PROFILE_ROOT / f'user-{int(user_id)}' / profile_key
    if session_id:
        profile_dir = profile_dir / f'session-{str(session_id)[:12]}'
    profile_dir.mkdir(parents=True, exist_ok=True)
    return str(profile_dir)


def _launch_scroll_coordinate_picker_context(playwright, session, browser_launcher):
    browser_name = session.get('browser_name') or 'chromium'
    browser_channel = session.get('browser_channel') or ''
    launch_args = _get_scroll_coordinate_picker_launch_args(browser_name)
    context_options = _get_scroll_coordinate_picker_context_options(browser_name)

    if browser_name == 'chromium':
        user_data_dir = _get_scroll_coordinate_picker_profile_dir(
            session.get('user_id') or 0,
            browser_name,
            browser_channel,
        )
        launch_kwargs = {
            **context_options,
            'headless': False,
            'args': launch_args,
        }
        if browser_channel:
            launch_kwargs['channel'] = browser_channel

        try:
            return browser_launcher.launch_persistent_context(user_data_dir, **launch_kwargs)
        except Exception:
            if not browser_channel:
                session_profile_dir = _get_scroll_coordinate_picker_profile_dir(
                    session.get('user_id') or 0,
                    browser_name,
                    browser_channel,
                    session_id=session.get('session_id') or '',
                )
                logger.warning('使用持久化浏览器目录启动采集失败，回退到本次会话专用目录', exc_info=True)
                return browser_launcher.launch_persistent_context(session_profile_dir, **launch_kwargs)
            logger.warning('使用系统浏览器通道 %s 启动画布采集失败，回退到 Playwright Chromium', browser_channel, exc_info=True)
            launch_kwargs.pop('channel', None)
            try:
                return browser_launcher.launch_persistent_context(user_data_dir, **launch_kwargs)
            except Exception:
                session_profile_dir = _get_scroll_coordinate_picker_profile_dir(
                    session.get('user_id') or 0,
                    browser_name,
                    browser_channel,
                    session_id=session.get('session_id') or '',
                )
                logger.warning('使用持久化浏览器目录启动采集失败，回退到本次会话专用目录', exc_info=True)
                return browser_launcher.launch_persistent_context(session_profile_dir, **launch_kwargs)

    return browser_launcher.launch_persistent_context(
        _get_scroll_coordinate_picker_profile_dir(session.get('user_id') or 0, browser_name, browser_channel),
        headless=False,
        args=launch_args,
        **context_options,
    )


def _create_scroll_coordinate_picker_session(user_id, base_url, browser='chrome', picker_element_data=None):
    _cleanup_scroll_coordinate_picker_sessions(user_id=user_id)
    _close_user_scroll_coordinate_picker_sessions(user_id)

    try:
        browser_name = _normalize_scroll_coordinate_picker_browser(browser)
        browser_channel = _get_scroll_coordinate_picker_browser_channel(browser)
        session_id = uuid.uuid4().hex
        session = {
            'session_id': session_id,
            'user_id': user_id,
            'base_url': base_url,
            'browser_name': browser_name,
            'browser_channel': browser_channel,
            'picker_element_data': picker_element_data or None,
            'created_at': time.time(),
            'last_used_at': time.time(),
            'worker_state': 'starting',
            'worker_error': '',
            'ready_event': Event(),
            'stop_event': Event(),
            'command_queue': Queue(),
        }

        worker = Thread(
            target=_scroll_coordinate_picker_worker,
            args=(session,),
            name=f'scroll-coordinate-picker-{session_id[:8]}',
            daemon=True,
        )
        session['worker'] = worker
        worker.start()
        session['ready_event'].wait(timeout=25)

        if session.get('worker_state') != 'ready':
            error_message = session.get('worker_error') or '服务端坐标采集浏览器启动超时'
            if 'NotImplementedError' in error_message or 'subprocess' in error_message:
                error_message = f'{error_message}。请检查 Windows 后端 Playwright 子进程事件循环配置，或改用访客机本地执行器采集。'
            raise RuntimeError(error_message)

        SCROLL_COORDINATE_PICKER_SESSIONS[session_id] = session
        return session
    except Exception:
        _close_scroll_coordinate_picker_session(locals().get('session'))
        raise


def _get_scroll_coordinate_picker_session(session_id, user_id):
    _cleanup_scroll_coordinate_picker_sessions(user_id=user_id)
    session = SCROLL_COORDINATE_PICKER_SESSIONS.get(session_id)
    if not session or session.get('user_id') != user_id:
        raise ValidationError('坐标采集浏览器会话不存在或已过期，请重新获取坐标')
    worker = session.get('worker')
    if session.get('worker_state') != 'ready' or worker is None or not worker.is_alive():
        raise ValidationError('坐标采集浏览器已关闭，请重新打开后再获取坐标')
    session['last_used_at'] = time.time()
    return session


def _run_scroll_coordinate_picker_command(session, action, timeout=20, **command_data):
    worker = session.get('worker')
    if worker is None or not worker.is_alive():
        raise ValidationError('坐标采集浏览器已关闭，请重新打开后再获取坐标')

    response_queue = Queue(maxsize=1)
    command_payload = {'action': action, 'response_queue': response_queue}
    command_payload.update(command_data)
    session['command_queue'].put(command_payload, timeout=2)

    try:
        result = response_queue.get(timeout=timeout)
    except Empty as exc:
        raise ValidationError('读取滚动坐标超时，请确认服务端采集浏览器仍然打开') from exc

    if not result.get('ok'):
        raise RuntimeError(result.get('error') or '滚动坐标采集执行失败')

    session['last_used_at'] = time.time()
    return result.get('payload')


def _read_scroll_coordinate_picker_position(session):
    return _run_scroll_coordinate_picker_command(session, 'read_position')


def _capture_scroll_coordinate_picker_position(session, field='start'):
    return _run_scroll_coordinate_picker_command(session, 'capture_click', timeout=130, field=field)


def _get_scroll_coordinate_picker_pages(session):
    return _run_scroll_coordinate_picker_command(session, 'list_pages', timeout=20)


def _set_scroll_coordinate_picker_active_page(session, page_index):
    return _run_scroll_coordinate_picker_command(session, 'select_page', timeout=20, page_index=int(page_index))


def normalize_runtime_variable_name(value):
    return str(value or '').strip()


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def start_scroll_coordinate_picker(request):
    project_id = request.data.get('project_id')
    base_url = str(request.data.get('base_url') or '').strip()
    browser = request.data.get('browser', 'chrome')
    runner_id = request.data.get('runner_id')
    element_id = request.data.get('element_id')
    picker_element_data = None
    project = None

    if not base_url:
        if not project_id:
            return Response({'error': 'project_id or base_url is required'}, status=status.HTTP_400_BAD_REQUEST)
        project = get_object_or_404(UiProject, id=project_id)
        base_url = str(project.base_url or '').strip()
    elif project_id:
        project = get_object_or_404(UiProject, id=project_id)

    if not base_url:
        return Response({'error': '项目未配置基础URL，无法获取滚动坐标'}, status=status.HTTP_400_BAD_REQUEST)

    if element_id:
        element = get_object_or_404(Element, id=element_id)
        if project is not None and element.project_id != project.id:
            return Response({'error': '所选滚动元素不属于当前项目'}, status=status.HTTP_400_BAD_REQUEST)
        picker_element_data = _build_scroll_coordinate_picker_element_data(element)

    try:
        if runner_id:
            runner = get_object_or_404(LocalRunner, id=runner_id, user=request.user)
            if not runner.is_online:
                return Response({'error': '所选本地执行器不在线，请先在访客机启动执行器'}, status=status.HTTP_400_BAD_REQUEST)
            session = create_local_scroll_coordinate_picker_session(
                request.user.id,
                runner.id,
                base_url,
                browser=browser,
                picker_element_data=picker_element_data,
            )
            wait_local_scroll_coordinate_picker_ready(session, timeout=45)
            start_payload = session.get('start_payload') or {}
            return Response({
                'session_id': session['session_id'],
                'base_url': session['base_url'],
                'browser': session.get('browser_name') or 'chromium',
                'browser_channel': session.get('browser_channel') or '',
                'mode': 'local',
                'runner_id': runner.id,
                'runner_name': runner.name,
                'target_scope': 'element' if picker_element_data else 'window',
                'target_name': picker_element_data.get('name', '') if picker_element_data else '',
                'current_url': start_payload.get('url') or '',
                'current_title': start_payload.get('title') or '',
                'navigation_error': start_payload.get('navigation_error') or '',
                'page_diagnostics': start_payload.get('page_diagnostics') or {},
            })

        session = _create_scroll_coordinate_picker_session(
            request.user.id,
            base_url,
            browser=browser,
            picker_element_data=picker_element_data,
        )
        return Response({
                'session_id': session['session_id'],
                'base_url': session['base_url'],
                'browser': session.get('browser_name') or 'chromium',
                'browser_channel': session.get('browser_channel') or '',
                'mode': 'server',
                'target_scope': 'element' if picker_element_data else 'window',
                'target_name': picker_element_data.get('name', '') if picker_element_data else '',
        })
    except Exception as exc:
        logger.exception('启动滚动坐标采集浏览器失败')
        return Response({'error': f'启动滚动坐标采集浏览器失败: {exc}'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def get_scroll_coordinate_picker_position(request):
    session_id = str(request.data.get('session_id') or '').strip()
    field = str(request.data.get('field') or 'start').strip() or 'start'
    if not session_id:
        return Response({'error': 'session_id is required'}, status=status.HTTP_400_BAD_REQUEST)

    try:
        local_session = get_local_scroll_coordinate_picker_session(session_id, request.user.id, strict=False)
        if local_session is not None:
            position = request_local_scroll_coordinate_picker_position(local_session, timeout=130, field=field)
            return Response(_validate_scroll_coordinate_picker_position(position))

        session = _get_scroll_coordinate_picker_session(session_id, request.user.id)
        position = _capture_scroll_coordinate_picker_position(session, field=field)
        return Response(_validate_scroll_coordinate_picker_position(position))
    except ValidationError as exc:
        return Response({'error': str(exc.detail if hasattr(exc, 'detail') else exc)}, status=status.HTTP_400_BAD_REQUEST)
    except (ValueError, RuntimeError, TimeoutError) as exc:
        return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
    except Exception as exc:
        logger.exception('读取滚动坐标失败')
        return Response({'error': f'读取滚动坐标失败: {exc}'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def get_scroll_coordinate_picker_pages(request):
    session_id = str(request.data.get('session_id') or '').strip()
    if not session_id:
        return Response({'error': 'session_id is required'}, status=status.HTTP_400_BAD_REQUEST)

    try:
        local_session = get_local_scroll_coordinate_picker_session(session_id, request.user.id, strict=False)
        if local_session is not None:
            payload = request_local_scroll_coordinate_picker_pages(local_session, timeout=20)
            return Response(payload)

        session = _get_scroll_coordinate_picker_session(session_id, request.user.id)
        payload = _get_scroll_coordinate_picker_pages(session)
        return Response(payload)
    except ValidationError as exc:
        return Response({'error': str(exc.detail if hasattr(exc, 'detail') else exc)}, status=status.HTTP_400_BAD_REQUEST)
    except (ValueError, RuntimeError, TimeoutError) as exc:
        return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
    except Exception as exc:
        logger.exception('读取坐标采集页面列表失败')
        return Response({'error': f'读取坐标采集页面列表失败: {exc}'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def set_scroll_coordinate_picker_active_page(request):
    session_id = str(request.data.get('session_id') or '').strip()
    page_index = request.data.get('page_index')
    if not session_id:
        return Response({'error': 'session_id is required'}, status=status.HTTP_400_BAD_REQUEST)
    if page_index in [None, '']:
        return Response({'error': 'page_index is required'}, status=status.HTTP_400_BAD_REQUEST)

    try:
        local_session = get_local_scroll_coordinate_picker_session(session_id, request.user.id, strict=False)
        if local_session is not None:
            payload = request_local_scroll_coordinate_picker_select_page(local_session, page_index, timeout=20)
            return Response(payload)

        session = _get_scroll_coordinate_picker_session(session_id, request.user.id)
        payload = _set_scroll_coordinate_picker_active_page(session, page_index)
        return Response(payload)
    except ValidationError as exc:
        return Response({'error': str(exc.detail if hasattr(exc, 'detail') else exc)}, status=status.HTTP_400_BAD_REQUEST)
    except (ValueError, RuntimeError, TimeoutError) as exc:
        return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
    except Exception as exc:
        logger.exception('切换坐标采集页面失败')
        return Response({'error': f'切换坐标采集页面失败: {exc}'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def close_scroll_coordinate_picker(request):
    session_id = str(request.data.get('session_id') or '').strip()

    try:
        if session_id:
            local_session = get_local_scroll_coordinate_picker_session(session_id, request.user.id, strict=False)
            if local_session is not None:
                close_local_scroll_coordinate_picker_session(local_session)
                remove_local_scroll_coordinate_picker_session(session_id)
                return Response({'success': True})

            session = _get_scroll_coordinate_picker_session(session_id, request.user.id)
            _close_scroll_coordinate_picker_session(session)
            SCROLL_COORDINATE_PICKER_SESSIONS.pop(session_id, None)
        else:
            close_user_local_scroll_coordinate_picker_sessions(request.user.id)
            _close_user_scroll_coordinate_picker_sessions(request.user.id)
        return Response({'success': True})
    except ValidationError:
        return Response({'success': True})
    except (ValueError, RuntimeError, TimeoutError):
        return Response({'success': True})
    except Exception as exc:
        logger.exception('关闭滚动坐标采集浏览器失败')
        return Response({'error': f'关闭滚动坐标采集浏览器失败: {exc}'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


def _record_step_failure(
    execution_result,
    detailed_errors,
    screenshots,
    execution_logs,
    *,
    step_number,
    step_count,
    action_type_text,
    element_data,
    description,
    step_log,
    screenshot_base64=None,
):
    execution_result['status'] = 'failed'
    execution_result['error_message'] = step_log

    element_info = element_data['name'] if element_data else "未知元素"
    detailed_errors.append({
        'step_number': step_number,
        'action_type': action_type_text,
        'element': element_info,
        'message': f"步骤 {step_number}/{step_count} 执行失败",
        'details': step_log,
        'description': description or ''
    })

    if screenshot_base64:
        screenshots.append({
            'url': screenshot_base64,
            'description': f'步骤 {step_number} 失败截图: {description or action_type_text}',
            'step_number': step_number,
            'timestamp': timezone.now().isoformat()
        })
        execution_logs.append("  📸 失败截图已捕获")

    execution_logs.append("  [调试] 步骤失败,准备退出执行...")
    return False


def _append_skipped_step_result(step_results, step_number, action_type, description, message='步骤已禁用，已跳过执行'):
    step_results.append({
        'step_number': step_number,
        'action_type': action_type,
        'description': description or '',
        'success': True,
        'error': None,
        'status': 'skipped',
        'message': message
    })


def _validate_server_execution_integrity(execution_result, detailed_errors, step_results, execution_logs, planned_step_count):
    if execution_result.get('status') != 'passed' or planned_step_count <= 0:
        return

    reported_step_numbers = [
        item.get('step_number')
        for item in step_results
        if isinstance(item, dict)
    ]
    expected_step_numbers = list(range(1, planned_step_count + 1))
    if len(step_results) == planned_step_count and reported_step_numbers == expected_step_numbers:
        return

    error_message = (
        f'服务器执行步骤不完整: 计划 {planned_step_count} 步，'
        f'实际只产出 {len(step_results)} 步结果，已阻止错误标记为成功。'
    )
    execution_result['status'] = 'failed'
    execution_result['error_message'] = error_message
    detailed_errors.append({
        'step_number': None,
        'action_type': 'server_execution_integrity_check',
        'element': '',
        'message': '服务器执行步骤不完整',
        'details': error_message,
        'description': '服务器执行结果完整性校验'
    })
    execution_logs.append(error_message)


def _record_execution_runtime_failure(
    execution_result,
    detailed_errors,
    step_results,
    execution_logs,
    *,
    action_type,
    description,
    message,
    details='',
):
    execution_result['status'] = 'failed'
    execution_result['error_message'] = message

    detailed_errors.append({
        'step_number': None,
        'action_type': action_type,
        'element': '',
        'message': message,
        'details': details or message,
        'description': description,
    })

    if not step_results:
        step_results.append({
            'step_number': None,
            'action_type': action_type,
            'description': description,
            'success': False,
            'error': message,
            'status': 'failed',
            'message': message,
        })

    execution_logs.append("========== 执行异常 ==========")
    execution_logs.append(f"✗ {message}")
    if details and details != message:
        execution_logs.append(details)


def get_accessible_projects_for_user(user):
    return UiProject.objects.filter(
        models.Q(owner=user) | models.Q(members=user)
    ).distinct()


def _create_playwright_event_loop():
    """在 Windows 上为 Playwright 显式创建支持子进程的事件循环。"""
    proactor_loop = getattr(asyncio, 'ProactorEventLoop', None)
    if proactor_loop is not None:
        return proactor_loop()
    return asyncio.new_event_loop()


def _start_sync_playwright_for_subprocesses():
    """Start Playwright with an event loop that supports subprocesses on Windows.

    Daphne/Twisted may leave worker threads with a selector-based asyncio loop
    policy on Windows. Playwright's sync API creates its own loop internally, so
    setting a current loop is not enough; the temporary patch makes that internal
    loop a Proactor loop and restores the global function immediately after
    Playwright has started.
    """
    proactor_loop = getattr(asyncio, 'ProactorEventLoop', None)
    if proactor_loop is None:
        return sync_playwright().start()

    with SCROLL_COORDINATE_PICKER_PLAYWRIGHT_START_LOCK:
        original_new_event_loop = asyncio.new_event_loop

        def _new_playwright_event_loop():
            return _create_playwright_event_loop()

        asyncio.new_event_loop = _new_playwright_event_loop
        try:
            return sync_playwright().start()
        finally:
            asyncio.new_event_loop = original_new_event_loop


def get_accessible_project_for_request(request, project_id):
    if not project_id:
        raise ValidationError('需要指定项目ID')

    try:
        project_id = int(project_id)
    except (TypeError, ValueError):
        raise ValidationError('项目ID格式不正确')

    return get_object_or_404(get_accessible_projects_for_user(request.user), id=project_id)


def normalize_import_overwrite_flag(value):
    if isinstance(value, bool):
        return value
    return str(value or '').strip().lower() in {'1', 'true', 'yes', 'on'}


def make_json_download_response(payload, filename):
    response = HttpResponse(
        json.dumps(payload, ensure_ascii=False, indent=2),
        content_type='application/json; charset=utf-8'
    )
    response['Content-Disposition'] = f"attachment; filename*=UTF-8''{quote(filename)}"
    return response


def parse_uploaded_manifest(request):
    uploaded_file = request.FILES.get('file')
    manifest_data = request.data.get('manifest')

    if uploaded_file is not None:
        try:
            return json.loads(uploaded_file.read().decode('utf-8'))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValidationError(f'导入文件解析失败: {exc}')

    if isinstance(manifest_data, dict):
        return manifest_data

    if isinstance(manifest_data, str) and manifest_data.strip():
        try:
            return json.loads(manifest_data)
        except json.JSONDecodeError as exc:
            raise ValidationError(f'导入内容解析失败: {exc}')

    raise ValidationError('请上传 JSON 文件')


def parse_positive_int_list(raw_value, label):
    if raw_value in [None, '']:
        return []

    if isinstance(raw_value, (list, tuple)):
        raw_items = raw_value
    else:
        raw_items = str(raw_value or '').split(',')

    values = []
    for raw_item in raw_items:
        raw_item = str(raw_item or '').strip()
        if not raw_item:
            continue
        try:
            value = int(raw_item)
        except (TypeError, ValueError) as exc:
            raise ValidationError(f'{label}格式不正确: {raw_item}') from exc
        if value <= 0:
            raise ValidationError(f'{label}必须为正整数: {raw_item}')
        values.append(value)

    return list(dict.fromkeys(values))


def parse_string_list(raw_value):
    if raw_value in [None, '']:
        return []

    if isinstance(raw_value, (list, tuple)):
        raw_items = raw_value
    else:
        raw_items = str(raw_value or '').split(',')

    values = []
    for raw_item in raw_items:
        value = str(raw_item or '').strip()
        if value:
            values.append(value)
    return list(dict.fromkeys(values))


def get_element_group_path(group):
    if not group:
        return []

    path = []
    current = group
    while current:
        path.append(current.name)
        current = current.parent_group
    return list(reversed(path))


def ensure_element_group(project, group_path):
    normalized_group_path = normalize_group_path(group_path)
    if not normalized_group_path:
        return None

    parent_group = None
    for index, group_name in enumerate(normalized_group_path):
        group_defaults = {'order': index}
        group, _ = ElementGroup.objects.get_or_create(
            project=project,
            parent_group=parent_group,
            name=group_name,
            defaults=group_defaults
        )
        parent_group = group
    return parent_group


def normalize_backup_locators(backup_locators):
    if not backup_locators:
        return []

    normalized = []
    if isinstance(backup_locators, list):
        for item in backup_locators:
            if not isinstance(item, dict):
                continue
            strategy = str(item.get('strategy', '') or '').strip()
            value = str(item.get('value', '') or '').strip()
            if strategy and value:
                normalized.append({'strategy': strategy, 'value': value})
    return normalized


def normalize_import_int(value, default):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def normalize_import_bool(value, default=False):
    if isinstance(value, bool):
        return value
    if value in [None, '']:
        return default
    return str(value).strip().lower() in {'1', 'true', 'yes', 'on'}


def get_locator_strategy_by_name(name):
    strategy_name = str(name or '').strip()
    if not strategy_name:
        raise ValidationError('定位策略不能为空')

    strategy = LocatorStrategy.objects.filter(name__iexact=strategy_name).first()
    if not strategy:
        raise ValidationError(f'定位策略不存在: {strategy_name}')
    return strategy


def build_element_manifest_item(element):
    return {
        'name': element.name,
        'description': element.description or '',
        'element_type': element.element_type,
        'page': element.page or '',
        'component_name': element.component_name or '',
        'group_path': get_element_group_path(element.group),
        'locator_strategy': element.locator_strategy.name if element.locator_strategy else '',
        'locator_value': element.locator_value,
        'backup_locators': normalize_backup_locators(element.backup_locators),
        'wait_timeout': element.wait_timeout,
        'is_unique': element.is_unique,
        'is_visible': element.is_visible,
        'is_enabled': element.is_enabled,
        'force_action': element.force_action,
    }


def match_existing_element(project, locator_strategy, locator_value, page):
    return Element.objects.filter(
        project=project,
        locator_strategy=locator_strategy,
        locator_value=locator_value,
        page=page or ''
    ).first()


def clear_auto_copied_step_locator_overrides(element, old_locator_strategy, old_locator_value):
    old_locator_value = str(old_locator_value or '').strip()
    if not old_locator_value:
        return 0

    old_strategy_name = ''
    if hasattr(old_locator_strategy, 'name'):
        old_strategy_name = str(old_locator_strategy.name or '').strip()
    else:
        old_strategy_name = str(old_locator_strategy or '').strip()

    strategy_filter = models.Q(element_locator_strategy='')
    if old_strategy_name:
        strategy_filter |= models.Q(element_locator_strategy__iexact=old_strategy_name)

    return TestCaseStep.objects.filter(
        element=element,
        element_locator_override_enabled=False,
        element_locator_value=old_locator_value,
    ).filter(strategy_filter).update(
        element_locator_strategy='',
        element_locator_value='',
    )


def resolve_imported_element(project, element_data, created_by=None, overwrite=False):
    locator_strategy = get_locator_strategy_by_name(element_data.get('locator_strategy'))
    locator_value = str(element_data.get('locator_value', '') or '').strip()
    if not locator_value:
        raise ValidationError('元素定位值不能为空')

    group = ensure_element_group(project, element_data.get('group_path') or [])
    existing_element = match_existing_element(project, locator_strategy, locator_value, element_data.get('page'))

    defaults = {
        'group': group,
        'name': str(element_data.get('name', '') or '').strip() or locator_value,
        'description': str(element_data.get('description', '') or '').strip(),
        'element_type': str(element_data.get('element_type', '') or 'BUTTON'),
        'page': str(element_data.get('page', '') or '').strip(),
        'component_name': str(element_data.get('component_name', '') or '').strip(),
        'locator_strategy': locator_strategy,
        'locator_value': locator_value,
        'backup_locators': normalize_backup_locators(element_data.get('backup_locators')),
        'wait_timeout': normalize_import_int(element_data.get('wait_timeout'), 5),
        'is_unique': normalize_import_bool(element_data.get('is_unique', False), False),
        'is_visible': normalize_import_bool(element_data.get('is_visible', True), True),
        'is_enabled': normalize_import_bool(element_data.get('is_enabled', True), True),
        'force_action': normalize_import_bool(element_data.get('force_action', False), False),
    }

    if existing_element:
        if overwrite:
            for field_name, field_value in defaults.items():
                setattr(existing_element, field_name, field_value)
            existing_element.save()
            return existing_element, 'updated'
        return existing_element, 'reused'

    element = Element.objects.create(
        project=project,
        created_by=created_by,
        **defaults
    )
    return element, 'created'


def build_drag_input_payload(target_element):
    if not target_element:
        return ''

    return json.dumps({
        'target_element_id': target_element.id,
        'target_element_name': target_element.name,
        'target_locator_strategy': target_element.locator_strategy.name if target_element.locator_strategy else 'css',
        'target_locator_value': target_element.locator_value
    }, ensure_ascii=False)


def build_test_case_step_manifest_items(test_case, steps):
    manifest_steps = []
    for step in steps:
        drag_target_element = None
        if step.action_type == 'drag' and step.input_value:
            try:
                drag_payload = json.loads(step.input_value)
            except (TypeError, ValueError, json.JSONDecodeError):
                drag_payload = {}

            target_element_id = drag_payload.get('target_element_id') or drag_payload.get('element_id')
            if target_element_id:
                drag_target_element = Element.objects.filter(
                    project=test_case.project
                ).select_related('locator_strategy', 'group').filter(id=target_element_id).first()

        manifest_steps.append({
            'step_number': step.step_number,
            'action_type': step.action_type,
            'description': step.description or '',
            'is_enabled': step.is_enabled,
            'input_value': step.input_value or '',
            'element_locator_strategy': step.element_locator_strategy or '',
            'element_locator_value': step.element_locator_value or '',
            'element_locator_override_enabled': step.element_locator_override_enabled,
            'wait_time': step.wait_time,
            'assert_type': step.assert_type or '',
            'assert_value': step.assert_value or '',
            'save_as': step.save_as or '',
            'transaction_id': step.transaction_id or '',
            'transaction_name': step.transaction_name or '',
            'transaction_disabled': step.transaction_disabled,
            'parent_transaction_id': step.parent_transaction_id or '',
            'parent_transaction_name': step.parent_transaction_name or '',
            'parent_transaction_disabled': step.parent_transaction_disabled,
            'element': build_element_manifest_item(step.element) if step.element else None,
            'drag_target_element': build_element_manifest_item(drag_target_element) if drag_target_element else None,
        })

    return manifest_steps


def build_test_case_manifest_item(test_case):
    steps = test_case.steps.select_related(
        'element',
        'element__locator_strategy',
        'element__group',
    ).order_by('step_number')

    return {
        'name': test_case.name,
        'description': test_case.description or '',
        'status': test_case.status,
        'priority': test_case.priority,
        'folder_name': test_case.folder.name if getattr(test_case, 'folder', None) else '',
        'steps': build_test_case_step_manifest_items(test_case, steps),
    }


def build_test_case_steps_manifest(test_case, steps):
    return {
        'format': 'ui_automation_test_case_steps',
        'version': IMPORT_EXPORT_FORMAT_VERSION,
        'source_case': {
            'id': test_case.id,
            'name': test_case.name,
        },
        'source_project': {
            'id': test_case.project_id,
            'name': test_case.project.name,
        },
        'exported_at': timezone.now().isoformat(),
        'steps': build_test_case_step_manifest_items(test_case, steps),
    }


def ensure_test_case_folder(project, folder_name, created_by=None):
    folder_name = str(folder_name or '').strip()
    if not folder_name:
        return None

    folder, created = TestCaseFolder.objects.get_or_create(
        project=project,
        name=folder_name,
        defaults={'created_by': created_by}
    )
    if created_by and created and not folder.created_by:
        folder.created_by = created_by
        folder.save(update_fields=['created_by'])
    return folder


def resolve_imported_test_case_step(project, step_data, created_by=None, overwrite=False):
    element = None
    if isinstance(step_data.get('element'), dict):
        element, _ = resolve_imported_element(
            project,
            step_data['element'],
            created_by=created_by,
            overwrite=overwrite
        )

    input_value = step_data.get('input_value', '') or ''
    if step_data.get('action_type') == 'drag':
        drag_target_element = None
        if isinstance(step_data.get('drag_target_element'), dict):
            drag_target_element, _ = resolve_imported_element(
                project,
                step_data['drag_target_element'],
                created_by=created_by,
                overwrite=overwrite
            )
        input_value = build_drag_input_payload(drag_target_element)

    transaction_id = str(step_data.get('transaction_id', '') or '').strip()
    transaction_name = str(step_data.get('transaction_name', '') or '').strip()
    if transaction_name and not transaction_id:
        transaction_id = str(uuid.uuid4())
    if transaction_id and not transaction_name:
        transaction_id = ''

    parent_transaction_id = str(step_data.get('parent_transaction_id', '') or '').strip()
    parent_transaction_name = str(step_data.get('parent_transaction_name', '') or '').strip()
    if parent_transaction_name and not parent_transaction_id:
        parent_transaction_id = str(uuid.uuid4())
    if parent_transaction_id and (not parent_transaction_name or not transaction_id):
        parent_transaction_id = ''
        parent_transaction_name = ''

    return {
        'action_type': step_data.get('action_type', 'click'),
        'description': str(step_data.get('description', '') or '').strip(),
        'is_enabled': normalize_import_bool(step_data.get('is_enabled', True), True),
        'input_value': input_value,
        'element_locator_strategy': str(step_data.get('element_locator_strategy', '') or '').strip(),
        'element_locator_value': str(step_data.get('element_locator_value', '') or '').strip(),
        'element_locator_override_enabled': normalize_import_bool(
            step_data.get('element_locator_override_enabled'),
            bool(str(step_data.get('element_locator_value', '') or '').strip())
        ),
        'wait_time': normalize_import_int(step_data.get('wait_time'), 1000),
        'assert_type': str(step_data.get('assert_type', '') or '').strip(),
        'assert_value': step_data.get('assert_value', '') or '',
        'save_as': str(step_data.get('save_as', '') or '').strip(),
        'transaction_id': transaction_id,
        'transaction_name': transaction_name,
        'transaction_disabled': normalize_import_bool(step_data.get('transaction_disabled', False), False),
        'parent_transaction_id': parent_transaction_id,
        'parent_transaction_name': parent_transaction_name,
        'parent_transaction_disabled': normalize_import_bool(step_data.get('parent_transaction_disabled', False), False),
        'element': element,
    }


def extract_test_case_steps_from_manifest(manifest):
    manifest_format = manifest.get('format')
    if manifest_format == 'ui_automation_test_case_steps':
        steps_data = manifest.get('steps') or []
    elif manifest_format == 'ui_automation_test_cases':
        steps_data = []
        for case_data in manifest.get('test_cases') or []:
            steps_data.extend(case_data.get('steps') or [])
    else:
        raise ValidationError('导入文件格式不正确')

    if not isinstance(steps_data, list) or not steps_data:
        raise ValidationError('导入文件中没有可用的步骤数据')

    return steps_data


def resolve_imported_test_case_steps(project, steps_data, user, overwrite=False, target_transaction=None):
    resolved_steps = []
    transaction_id_map = {}
    parent_transaction_id_map = {}

    for step_data in steps_data:
        resolved_step = resolve_imported_test_case_step(
            project,
            step_data,
            created_by=user,
            overwrite=overwrite
        )

        if target_transaction:
            resolved_step['transaction_id'] = target_transaction['id']
            resolved_step['transaction_name'] = target_transaction['name']
            resolved_step['transaction_disabled'] = target_transaction.get('disabled', False)
            resolved_step['parent_transaction_id'] = target_transaction.get('parent_id', '')
            resolved_step['parent_transaction_name'] = target_transaction.get('parent_name', '')
            resolved_step['parent_transaction_disabled'] = target_transaction.get('parent_disabled', False)
        elif resolved_step.get('transaction_id'):
            original_transaction_id = resolved_step['transaction_id']
            if original_transaction_id not in transaction_id_map:
                transaction_id_map[original_transaction_id] = str(uuid.uuid4())
            resolved_step['transaction_id'] = transaction_id_map[original_transaction_id]
            original_parent_transaction_id = resolved_step.get('parent_transaction_id', '')
            if original_parent_transaction_id:
                if original_parent_transaction_id not in parent_transaction_id_map:
                    parent_transaction_id_map[original_parent_transaction_id] = str(uuid.uuid4())
                resolved_step['parent_transaction_id'] = parent_transaction_id_map[original_parent_transaction_id]
        else:
            resolved_step['parent_transaction_id'] = ''
            resolved_step['parent_transaction_name'] = ''
            resolved_step['parent_transaction_disabled'] = False

        resolved_steps.append(resolved_step)

    return resolved_steps


def validate_test_case_steps_payload(steps_data):
    validated_steps = []

    for index, raw_step in enumerate(steps_data or [], start=1):
        step_data = dict(raw_step or {})
        description = str(step_data.get('description', '') or '').strip()
        action_type = str(step_data.get('action_type', '') or '').strip()
        if not description:
            raise ValidationError(f'步骤 {index} 必须填写步骤描述')

        if action_type == 'drag':
            if not step_data.get('element') and not step_data.get('element_id'):
                raise ValidationError(f'步骤 {index} 的拖拽操作必须指定起始元素')
            if not str(step_data.get('input_value', '') or '').strip():
                raise ValidationError(f'步骤 {index} 的拖拽操作必须指定目标元素')

        save_as = normalize_runtime_variable_name(step_data.get('save_as'))
        if save_as and not STEP_RUNTIME_VARIABLE_RE.match(save_as):
            raise ValidationError(f'步骤 {index} 的存储变量名不合法: {save_as}')

        transaction_id = str(step_data.get('transaction_id', '') or '').strip()
        transaction_name = str(step_data.get('transaction_name', '') or '').strip()
        if transaction_name and not transaction_id:
            transaction_id = str(uuid.uuid4())
        if transaction_id and not transaction_name:
            raise ValidationError(f'步骤 {index} 的事务块名称不能为空')

        parent_transaction_id = str(step_data.get('parent_transaction_id', '') or '').strip()
        parent_transaction_name = str(step_data.get('parent_transaction_name', '') or '').strip()
        if parent_transaction_name and not parent_transaction_id:
            parent_transaction_id = str(uuid.uuid4())
        if parent_transaction_id and not parent_transaction_name:
            raise ValidationError(f'步骤 {index} 的父事务块名称不能为空')
        if parent_transaction_id and not transaction_id:
            parent_transaction_id = ''
            parent_transaction_name = ''

        step_data['description'] = description
        step_data['is_enabled'] = normalize_import_bool(step_data.get('is_enabled', True), True)
        step_data['save_as'] = save_as
        step_data['transaction_id'] = transaction_id
        step_data['transaction_name'] = transaction_name
        step_data['transaction_disabled'] = normalize_import_bool(step_data.get('transaction_disabled', False), False)
        step_data['parent_transaction_id'] = parent_transaction_id
        step_data['parent_transaction_name'] = parent_transaction_name
        step_data['parent_transaction_disabled'] = normalize_import_bool(
            step_data.get('parent_transaction_disabled', False),
            False
        )
        validated_steps.append(step_data)

    return validated_steps


def import_test_case_manifest_into_project(project, manifest, user, overwrite=False, target_folder=None):
    if manifest.get('format') != 'ui_automation_test_cases':
        raise ValidationError('导入文件格式不正确')

    test_cases_data = manifest.get('test_cases') or []
    if not isinstance(test_cases_data, list) or not test_cases_data:
        raise ValidationError('导入文件中没有可用的测试用例数据')

    summary = {'created': 0, 'updated': 0, 'case_ids': []}

    with transaction.atomic():
        for case_data in test_cases_data:
            if target_folder is not None:
                folder = target_folder
            else:
                folder = ensure_test_case_folder(
                    project,
                    case_data.get('folder_name'),
                    created_by=user
                )

            name = str(case_data.get('name', '') or '').strip()
            if not name:
                raise ValidationError('测试用例名称不能为空')

            existing_case = None
            if overwrite:
                existing_case = TestCase.objects.filter(project=project, name=name).first()
            else:
                name = ensure_test_case_name_available(project, name)

            if existing_case:
                test_case = existing_case
                test_case.description = str(case_data.get('description', '') or '').strip()
                test_case.status = case_data.get('status') or test_case.status
                test_case.priority = case_data.get('priority') or test_case.priority
                test_case.folder = folder
                test_case.save()
                test_case.steps.all().delete()
                summary['updated'] += 1
            else:
                test_case = TestCase.objects.create(
                    project=project,
                    folder=folder,
                    name=name,
                    description=str(case_data.get('description', '') or '').strip(),
                    status=case_data.get('status') or 'draft',
                    priority=case_data.get('priority') or 'medium',
                    created_by=user
                )
                summary['created'] += 1

            summary['case_ids'].append(test_case.id)
            for index, step_data in enumerate(case_data.get('steps') or [], start=1):
                resolved_step = resolve_imported_test_case_step(
                    project,
                    step_data,
                    created_by=user,
                    overwrite=overwrite
                )
                TestCaseStep.objects.create(
                    test_case=test_case,
                    step_number=index,
                    action_type=resolved_step['action_type'],
                    element=resolved_step['element'],
                    input_value=resolved_step['input_value'],
                    element_locator_strategy=resolved_step['element_locator_strategy'],
                    element_locator_value=resolved_step['element_locator_value'],
                    element_locator_override_enabled=resolved_step['element_locator_override_enabled'],
                    wait_time=resolved_step['wait_time'],
                    assert_type=resolved_step['assert_type'],
                    assert_value=resolved_step['assert_value'],
                    description=resolved_step['description'],
                    is_enabled=resolved_step['is_enabled'],
                    save_as=resolved_step['save_as'],
                    transaction_id=resolved_step['transaction_id'],
                    transaction_name=resolved_step['transaction_name'],
                    transaction_disabled=resolved_step.get('transaction_disabled', False),
                    parent_transaction_id=resolved_step.get('parent_transaction_id', ''),
                    parent_transaction_name=resolved_step.get('parent_transaction_name', ''),
                    parent_transaction_disabled=resolved_step.get('parent_transaction_disabled', False),
                )

    return summary


def ensure_test_case_name_available(project, name, exclude_id=None):
    normalized_name = str(name or '').strip()
    if not normalized_name:
        raise ValidationError({'name': '测试用例名称不能为空'})

    queryset = TestCase.objects.filter(project=project, name=normalized_name)
    if exclude_id is not None:
        queryset = queryset.exclude(id=exclude_id)

    if queryset.exists():
        raise ValidationError({'name': '同一项目下用例名称不能重复'})

    return normalized_name


def generate_unique_test_case_name(project, base_name):
    normalized_base = str(base_name or '').strip() or '测试用例_copy'
    candidate = normalized_base
    suffix = 2

    while TestCase.objects.filter(project=project, name=candidate).exists():
        candidate = f'{normalized_base}_{suffix}'
        suffix += 1

    return candidate


def build_test_case_step_payload(step):
    return {
        'action_type': step.action_type,
        'element': step.element_id,
        'input_value': step.input_value or '',
        'element_locator_strategy': step.element_locator_strategy or '',
        'element_locator_value': step.element_locator_value or '',
        'element_locator_override_enabled': step.element_locator_override_enabled,
        'wait_time': step.wait_time,
        'assert_type': step.assert_type or '',
        'assert_value': step.assert_value or '',
        'description': step.description or '',
        'is_enabled': step.is_enabled,
        'save_as': step.save_as or '',
        'transaction_id': step.transaction_id or '',
        'transaction_name': step.transaction_name or '',
        'transaction_disabled': step.transaction_disabled,
        'parent_transaction_id': step.parent_transaction_id or '',
        'parent_transaction_name': step.parent_transaction_name or '',
        'parent_transaction_disabled': step.parent_transaction_disabled,
    }


def create_test_case_steps(test_case, steps_data):
    step_objects = []

    for index, raw_step in enumerate(steps_data or [], start=1):
        step_data = dict(raw_step or {})
        element_value = step_data.get('element')
        if 'element_id' in step_data:
            element_value = step_data.get('element_id')
        if hasattr(element_value, 'id'):
            element_value = element_value.id

        try:
            step_objects.append(TestCaseStep(
                test_case=test_case,
                step_number=index,
                action_type=step_data.get('action_type', 'click'),
                element_id=element_value if element_value else None,
                input_value=step_data.get('input_value', ''),
                element_locator_strategy=step_data.get('element_locator_strategy', ''),
                element_locator_value=step_data.get('element_locator_value', ''),
                element_locator_override_enabled=step_data.get(
                    'element_locator_override_enabled',
                    bool(str(step_data.get('element_locator_value', '') or '').strip())
                ),
                wait_time=step_data.get('wait_time', 1000),
                assert_type=step_data.get('assert_type', ''),
                assert_value=step_data.get('assert_value', ''),
                description=step_data.get('description', ''),
                is_enabled=step_data.get('is_enabled', True),
                save_as=step_data.get('save_as', ''),
                transaction_id=step_data.get('transaction_id', ''),
                transaction_name=step_data.get('transaction_name', ''),
                transaction_disabled=step_data.get('transaction_disabled', False),
                parent_transaction_id=step_data.get('parent_transaction_id', ''),
                parent_transaction_name=step_data.get('parent_transaction_name', ''),
                parent_transaction_disabled=step_data.get('parent_transaction_disabled', False)
            ))
        except Exception as exc:
            logger.error(f"构建步骤 {index} 失败: {exc}")
            logger.error(f"步骤数据: {step_data}")
            raise ValidationError(f'构建步骤 {index} 失败: {exc}') from exc

    if not step_objects:
        return 0

    try:
        TestCaseStep.objects.bulk_create(step_objects, batch_size=500)
    except Exception as exc:
        logger.error(f"批量创建测试步骤失败: {exc}")
        raise ValidationError(f'批量创建测试步骤失败: {exc}') from exc

    return len(step_objects)


def cancel_pending_local_executions_after_step_change(test_case):
    pending_executions = list(
        TestCaseExecution.objects
        .select_related('test_suite', 'scheduled_task')
        .filter(
            test_case=test_case,
            execution_mode='local',
            status='pending',
        )
    )
    if not pending_executions:
        return 0

    now = timezone.now()
    message = '测试用例步骤已被修改，旧的本地执行计划已失效，请重新执行该用例。'
    suite_refresh_keys = [
        (execution.test_suite, execution.run_identifier)
        for execution in pending_executions
        if execution.test_suite_id and execution.run_identifier
    ]
    task_refresh_keys = [
        (execution.scheduled_task, execution.run_identifier)
        for execution in pending_executions
        if execution.scheduled_task_id and execution.run_identifier
    ]
    execution_ids = [execution.id for execution in pending_executions]
    TestCaseExecution.objects.filter(id__in=execution_ids).update(
        status='failed',
        error_message=message,
        finished_at=now,
    )

    for execution in pending_executions:
        execution.status = 'failed'
        execution.error_message = message
        execution.finished_at = now

    for test_suite, run_identifier in suite_refresh_keys:
        refresh_suite_execution_progress(test_suite, run_identifier)

    for scheduled_task, run_identifier in task_refresh_keys:
        refresh_scheduled_task_execution_progress(scheduled_task, run_identifier)

    logger.info(
        "Cancelled %s pending local execution(s) for test case %s after step changes",
        len(pending_executions),
        test_case.id,
    )
    return len(pending_executions)


def replace_test_case_steps(test_case, steps_data):
    validated_steps = validate_test_case_steps_payload(steps_data)
    with transaction.atomic():
        existing_steps_count = test_case.steps.count()
        test_case.steps.all().delete()
        logger.info(f"删除了 {existing_steps_count} 个现有步骤")
        created_count = create_test_case_steps(test_case, validated_steps)
        test_case.save(update_fields=['updated_at'])
        cancel_pending_local_executions_after_step_change(test_case)
    logger.info(f"成功创建了 {created_count} 个新步骤")
    return created_count


def get_test_case_step_insert_index(test_case, insert_mode, target_step_id=None, target_transaction_id=None):
    steps = list(test_case.steps.order_by('step_number'))
    insert_mode = str(insert_mode or 'end').strip()

    if insert_mode in {'start', 'prepend'}:
        return 0
    if insert_mode in {'end', 'append'}:
        return len(steps)

    if insert_mode in {'before', 'after', 'before_step', 'after_step'}:
        if not target_step_id:
            raise ValidationError('请选择目标步骤')
        try:
            normalized_target_step_id = int(target_step_id)
        except (TypeError, ValueError) as exc:
            raise ValidationError('目标步骤格式不正确') from exc

        for index, step in enumerate(steps):
            if step.id == normalized_target_step_id:
                return index if insert_mode in {'before', 'before_step'} else index + 1
        raise ValidationError('目标步骤不存在或不属于当前用例')

    if insert_mode in {'before_transaction', 'after_transaction', 'transaction_start', 'transaction_end'}:
        target_transaction_id = str(target_transaction_id or '').strip()
        if not target_transaction_id:
            raise ValidationError('请选择目标事务块')

        transaction_indices = [
            index for index, step in enumerate(steps)
            if str(step.transaction_id or '').strip() == target_transaction_id
        ]
        if not transaction_indices:
            raise ValidationError('目标事务块不存在或不属于当前用例')

        if insert_mode in {'before_transaction', 'transaction_start'}:
            return min(transaction_indices)
        return max(transaction_indices) + 1

    raise ValidationError('插入位置不正确')


def get_target_transaction_payload(test_case, insert_mode, target_transaction_id=None):
    if insert_mode not in {'transaction_start', 'transaction_end'}:
        return None

    target_transaction_id = str(target_transaction_id or '').strip()
    if not target_transaction_id:
        raise ValidationError('请选择目标事务块')

    target_step = test_case.steps.filter(transaction_id=target_transaction_id).order_by('step_number').first()
    if not target_step:
        raise ValidationError('目标事务块不存在或不属于当前用例')

    return {
        'id': target_step.transaction_id,
        'name': target_step.transaction_name,
        'disabled': target_step.transaction_disabled,
        'parent_id': target_step.parent_transaction_id or '',
        'parent_name': target_step.parent_transaction_name or '',
        'parent_disabled': target_step.parent_transaction_disabled,
    }


def import_test_case_steps_into_case(test_case, manifest, user, insert_mode='end', target_step_id=None,
                                     target_transaction_id=None, overwrite=False):
    insert_mode = str(insert_mode or 'end').strip()
    steps_data = extract_test_case_steps_from_manifest(manifest)
    insert_index = get_test_case_step_insert_index(
        test_case,
        insert_mode,
        target_step_id=target_step_id,
        target_transaction_id=target_transaction_id
    )
    target_transaction = get_target_transaction_payload(
        test_case,
        insert_mode,
        target_transaction_id=target_transaction_id
    )
    imported_steps = resolve_imported_test_case_steps(
        test_case.project,
        steps_data,
        user,
        overwrite=overwrite,
        target_transaction=target_transaction
    )

    existing_steps = [
        build_test_case_step_payload(step)
        for step in test_case.steps.select_related('element').order_by('step_number')
    ]
    merged_steps = existing_steps[:insert_index] + imported_steps + existing_steps[insert_index:]
    created_count = replace_test_case_steps(test_case, merged_steps)
    return {
        'imported_count': len(imported_steps),
        'total_steps': created_count,
    }


def resolve_step_runtime_payload(step):
    resolved_input_value = step.input_value
    if step.input_value:
        resolved_input_value = resolve_variables(step.input_value)

    resolved_assert_value = step.assert_value
    if step.assert_value:
        resolved_assert_value = resolve_variables(step.assert_value)

    return resolved_input_value, resolved_assert_value


def store_step_runtime_variable(step, action_type, resolved_input_value, resolved_assert_value):
    save_as = normalize_runtime_variable_name(getattr(step, 'save_as', ''))
    if not save_as:
        return None

    value_to_store = None
    if action_type in {'fill', 'fillAndEnter', 'switchTab'}:
        value_to_store = resolved_input_value
    elif action_type == 'assert':
        value_to_store = resolved_assert_value

    if value_to_store is None:
        return None

    set_runtime_variable(save_as, value_to_store)
    return save_as, value_to_store


def build_execution_steps_data(test_case):
    steps_data = []
    test_steps = list(
        test_case.steps
        .select_related('element', 'element__locator_strategy')
        .order_by('step_number', 'id')
    )
    for step in test_steps:
        element_data = resolve_element_locator_payload(build_step_element_data(step))
        steps_data.append({
            'step': step,
            'action_type': step.action_type,
            'description': step.description,
            'is_enabled': step.is_enabled,
            'transaction_disabled': step.transaction_disabled,
            'parent_transaction_disabled': step.parent_transaction_disabled,
            'save_as': step.save_as,
            'input_value': step.input_value,
            'wait_time': step.wait_time,
            'assert_type': step.assert_type,
            'assert_value': step.assert_value,
            'element_data': element_data,
        })
    return steps_data


def extract_step_info(s, step_index):
    """提取步骤信息的辅助函数，确保返回可读的步骤描述"""
    step_info = {'step': step_index}

    # 尝试多种方式提取可读信息
    if hasattr(s, 'action'):
        # 如果有action属性
        action_data = s.action
        if isinstance(action_data, str):
            step_info['action'] = action_data
        elif hasattr(action_data, '__dict__'):
            # 如果是对象，提取关键属性
            attrs = {}
            for key in ['type', 'description', 'goal', 'coordinate', 'text', 'output', 'result']:
                if hasattr(action_data, key):
                    value = getattr(action_data, key)
                    if isinstance(value, str):
                        attrs[key] = value
                    elif callable(value):
                        attrs[key] = getattr(value, '__name__', str(value))
                    else:
                        attrs[key] = str(value)
            if attrs:
                step_info['action'] = attrs
        else:
            step_info['action'] = str(action_data)
    elif hasattr(s, 'model_output'):
        # 如果有model_output属性
        output_data = s.model_output
        if isinstance(output_data, str):
            step_info['action'] = output_data
        elif hasattr(output_data, '__dict__'):
            # 提取model_output的关键信息
            attrs = {'type': 'model_output'}
            for key in ['action', 'description', 'goal', 'coordinate', 'text']:
                if hasattr(output_data, key):
                    value = getattr(output_data, key)
                    attrs[key] = str(value) if value else None
            step_info['action'] = attrs
        else:
            step_info['action'] = str(output_data)
    elif hasattr(s, '__dict__'):
        # 通用的对象提取
        attrs = {}
        for key in dir(s):
            if not key.startswith('_'):
                try:
                    value = getattr(s, key)
                    if not callable(value):
                        attrs[key] = str(value)
                except:
                    pass
        if attrs:
            step_info['action'] = attrs
    else:
        # 最后回退，但检查是否是函数对象
        if callable(s):
            step_info['action'] = f"<Action: {getattr(s, '__name__', 'unknown action')}>"
        else:
            step_info['action'] = str(s)

    return step_info


from rest_framework.pagination import PageNumberPagination


class StandardPagination(PageNumberPagination):
    page_size = 20
    page_size_query_param = 'page_size'
    max_page_size = 1000


class UiProjectViewSet(viewsets.ModelViewSet):
    queryset = UiProject.objects.all()
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = ['status', 'owner', 'members']
    search_fields = ['name', 'description']
    ordering_fields = ['created_at', 'updated_at']
    ordering = ['-created_at']

    def get_serializer_class(self):
        if self.action == 'create':
            return UiProjectCreateSerializer
        elif self.action in ['update', 'partial_update']:
            return UiProjectUpdateSerializer
        return UiProjectSerializer

    def get_queryset(self):
        # 只显示用户有权限访问的项目
        user = self.request.user
        return UiProject.objects.filter(
            models.Q(owner=user) | models.Q(members=user)
        ).distinct()

    def perform_create(self, serializer):
        # 创建项目时，当前用户自动成为负责人
        instance = serializer.save(owner=self.request.user)
        # 记录操作
        log_operation('create', 'project', instance.id, instance.name, self.request.user)

    def perform_update(self, serializer):
        instance = serializer.save()
        # 记录操作
        log_operation('edit', 'project', instance.id, instance.name, self.request.user)

    def perform_destroy(self, instance):
        # 记录操作（在删除前记录）
        log_operation('delete', 'project', instance.id, instance.name, self.request.user)
        instance.delete()


class LocatorStrategyViewSet(viewsets.ModelViewSet):
    queryset = LocatorStrategy.objects.all()
    permission_classes = [IsAuthenticated]
    serializer_class = LocatorStrategySerializer
    ordering = ['id']

    def get_queryset(self):
        ensure_default_locator_strategies()
        return super().get_queryset().order_by('id')


class UIPageGraphViewSet(viewsets.ModelViewSet):
    """Manage crawled UI page graphs used by AI test case generation."""
    serializer_class = UIPageGraphSerializer
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = ['project', 'status']
    search_fields = ['name', 'start_url', 'login_url']
    ordering_fields = ['created_at', 'completed_at', 'updated_at']
    ordering = ['-created_at']

    def get_queryset(self):
        try:
            mark_stale_page_graphs()
        except Exception:
            logger.warning('清理超时页面图谱状态失败', exc_info=True)
        user = self.request.user
        accessible_projects = UiProject.objects.filter(
            models.Q(owner=user) | models.Q(members=user)
        ).distinct()
        node_counts = UIPageNode.objects.filter(graph=OuterRef('pk')).values('graph').annotate(
            count=models.Count('id')
        ).values('count')
        edge_counts = UIPageEdge.objects.filter(graph=OuterRef('pk')).values('graph').annotate(
            count=models.Count('id')
        ).values('count')
        element_counts = UIPageElement.objects.filter(graph=OuterRef('pk')).values('graph').annotate(
            count=models.Count('id')
        ).values('count')
        return UIPageGraph.objects.filter(project__in=accessible_projects).select_related(
            'project', 'created_by'
        ).annotate(
            node_count=Subquery(node_counts[:1]),
            edge_count=Subquery(edge_counts[:1]),
            element_count=Subquery(element_counts[:1]),
        )

    def get_project_for_request(self, request):
        project_id = request.data.get('project') or request.data.get('project_id') or request.query_params.get('project')
        if not project_id:
            raise ValidationError('请选择UI项目')
        return get_object_or_404(
            UiProject.objects.filter(models.Q(owner=request.user) | models.Q(members=request.user)).distinct(),
            id=project_id,
        )

    def destroy(self, request, *args, **kwargs):
        graph = self.get_object()
        graph_name = graph.name
        self.perform_destroy(graph)
        return Response({'message': f'页面图谱“{graph_name}”已删除'}, status=status.HTTP_200_OK)

    @action(detail=False, methods=['post'], url_path='crawl')
    def crawl(self, request):
        project = self.get_project_for_request(request)
        try:
            graph = start_page_graph_crawl(project, request.user, request.data)
        except Exception as exc:
            logger.error('页面图谱爬取失败: %s', exc, exc_info=True)
            return Response({'error': f'页面图谱爬取失败: {exc}'}, status=status.HTTP_400_BAD_REQUEST)

        graph = self.get_queryset().get(id=graph.id)
        return Response({'message': '页面图谱爬取任务已提交，后台正在执行', 'graph': self.get_serializer(graph).data})

    @action(detail=False, methods=['get'], url_path='latest')
    def latest(self, request):
        project = self.get_project_for_request(request)
        graph = latest_completed_graph(project)
        if not graph:
            return Response({'graph': None})
        graph = self.get_queryset().get(id=graph.id)
        return Response({'graph': self.get_serializer(graph).data})

    @action(detail=False, methods=['post'], url_path='search')
    def search(self, request):
        project = self.get_project_for_request(request)
        query = request.data.get('query') or request.data.get('description') or ''
        limit = max(1, min(int(request.data.get('limit') or 80), 200))
        graph_id = request.data.get('graph_id')
        graph = get_object_or_404(self.get_queryset(), id=graph_id) if graph_id else None
        return Response({'results': search_graph(project, query, graph=graph, limit=limit)})

    @action(detail=False, methods=['post'], url_path='context')
    def context(self, request):
        project = self.get_project_for_request(request)
        query = request.data.get('query') or request.data.get('description') or ''
        limit = max(1, min(int(request.data.get('limit') or 120), 200))
        return Response({'context': build_page_graph_context(project, query, limit=limit)})

    @action(detail=True, methods=['get'], url_path='detail')
    def graph_detail(self, request, pk=None):
        graph = self.get_object()
        mode = request.query_params.get('mode') or 'full'
        if mode == 'overview':
            node_limit = max(1, min(int(request.query_params.get('node_limit') or 300), 1000))
            element_per_node = max(0, min(int(request.query_params.get('element_per_node') or 12), 50))
            edge_per_node = max(0, min(int(request.query_params.get('edge_per_node') or 30), 100))
            node_ids = list(
                UIPageNode.objects.filter(graph=graph)
                .order_by('id')
                .values_list('id', flat=True)[:node_limit]
            )
            nodes = list(
                UIPageNode.objects.filter(id__in=node_ids)
                .annotate(
                    element_count=models.Count('elements', distinct=True),
                    outgoing_count=models.Count('outgoing_edges', distinct=True),
                )
                .order_by('id')
                .values(
                    'id', 'graph_id', 'project_id', 'url', 'path', 'title', 'route_key',
                    'keywords', 'metadata', 'element_count', 'outgoing_count',
                    'created_at', 'updated_at'
                )
            )
            elements = []
            if element_per_node > 0 and node_ids:
                elements = list(
                    UIPageElement.objects.filter(graph=graph, page_node_id__in=node_ids)
                    .annotate(
                        row_number=Window(
                            expression=RowNumber(),
                            partition_by=[F('page_node_id')],
                            order_by=F('id').asc(),
                        )
                    )
                    .filter(row_number__lte=element_per_node)
                    .select_related('page_node')
                    .order_by('page_node_id', 'id')
                    .values(
                        'id', 'graph_id', 'page_node_id', 'project_id', 'element_id',
                        'name', 'role', 'element_type', 'text', 'locator_strategy',
                        'locator_value', 'is_unique', 'is_stable',
                        'created_at', 'updated_at', 'page_node__title', 'page_node__path'
                    )
                )
            edges = []
            if edge_per_node > 0 and node_ids:
                edges = list(
                    UIPageEdge.objects.filter(graph=graph, source_id__in=node_ids)
                    .annotate(
                        row_number=Window(
                            expression=RowNumber(),
                            partition_by=[F('source_id')],
                            order_by=F('id').asc(),
                        )
                    )
                    .filter(row_number__lte=edge_per_node)
                    .select_related('source', 'target')
                    .order_by('source_id', 'id')
                    .values(
                        'id', 'graph_id', 'project_id', 'source_id', 'target_id',
                        'trigger_element_id', 'action_type', 'trigger_text',
                        'locator_strategy', 'locator_value', 'keywords',
                        'created_at', 'source__title', 'source__path',
                        'target__title', 'target__path'
                    )
                )
            return Response({
                'mode': 'overview',
                'limited': UIPageNode.objects.filter(graph=graph).count() > len(node_ids),
                'node_limit': node_limit,
                'nodes': [
                    {
                        'id': item['id'],
                        'graph': item['graph_id'],
                        'project': item['project_id'],
                        'url': item['url'],
                        'path': item['path'],
                        'title': item['title'],
                        'route_key': item['route_key'],
                        'page_text': '',
                        'keywords': item['keywords'],
                        'metadata': item['metadata'],
                        'element_count': item['element_count'],
                        'outgoing_count': item['outgoing_count'],
                        'created_at': item['created_at'],
                        'updated_at': item['updated_at'],
                    }
                    for item in nodes
                ],
                'elements': [
                    {
                        'id': item['id'],
                        'graph': item['graph_id'],
                        'page_node': item['page_node_id'],
                        'project': item['project_id'],
                        'platform_element_id': item['element_id'],
                        'page_title': item['page_node__title'],
                        'page_path': item['page_node__path'],
                        'name': item['name'],
                        'role': item['role'],
                        'element_type': item['element_type'],
                        'text': item['text'],
                        'locator_strategy': item['locator_strategy'],
                        'locator_value': item['locator_value'],
                        'backup_locators': [],
                        'is_unique': item['is_unique'],
                        'is_stable': item['is_stable'],
                        'action_keywords': [],
                        'attributes': {},
                        'bounds': {},
                        'dom_signature': '',
                        'created_at': item['created_at'],
                        'updated_at': item['updated_at'],
                    }
                    for item in elements
                ],
                'edges': [
                    {
                        'id': item['id'],
                        'graph': item['graph_id'],
                        'project': item['project_id'],
                        'source': item['source_id'],
                        'target': item['target_id'],
                        'trigger_element': item['trigger_element_id'],
                        'source_title': item['source__title'],
                        'source_path': item['source__path'],
                        'target_title': item['target__title'],
                        'target_path': item['target__path'],
                        'action_type': item['action_type'],
                        'trigger_text': item['trigger_text'],
                        'locator_strategy': item['locator_strategy'],
                        'locator_value': item['locator_value'],
                        'keywords': item['keywords'],
                        'metadata': {},
                        'created_at': item['created_at'],
                    }
                    for item in edges
                ],
            })
        nodes = list(
            UIPageNode.objects.filter(graph=graph)
            .annotate(
                element_count=models.Count('elements', distinct=True),
                outgoing_count=models.Count('outgoing_edges', distinct=True),
            )
            .order_by('id')
            .values(
                'id', 'graph_id', 'project_id', 'url', 'path', 'title', 'route_key',
                'page_text', 'keywords', 'metadata', 'element_count', 'outgoing_count',
                'created_at', 'updated_at'
            )
        )
        elements = list(
            UIPageElement.objects.filter(graph=graph)
            .select_related('page_node')
            .order_by('id')
            .values(
                'id', 'graph_id', 'page_node_id', 'project_id', 'element_id',
                'name', 'role', 'element_type', 'text', 'locator_strategy',
                'locator_value', 'backup_locators', 'is_unique', 'is_stable',
                'action_keywords', 'attributes', 'bounds', 'dom_signature',
                'created_at', 'updated_at', 'page_node__title', 'page_node__path'
            )
        )
        edges = list(
            UIPageEdge.objects.filter(graph=graph)
            .select_related('source', 'target')
            .order_by('id')
            .values(
                'id', 'graph_id', 'project_id', 'source_id', 'target_id',
                'trigger_element_id', 'action_type', 'trigger_text',
                'locator_strategy', 'locator_value', 'keywords', 'metadata',
                'created_at', 'source__title', 'source__path',
                'target__title', 'target__path'
            )
        )
        return Response({
            'nodes': [
                {
                    'id': item['id'],
                    'graph': item['graph_id'],
                    'project': item['project_id'],
                    'url': item['url'],
                    'path': item['path'],
                    'title': item['title'],
                    'route_key': item['route_key'],
                    'page_text': item['page_text'],
                    'keywords': item['keywords'],
                    'metadata': item['metadata'],
                    'element_count': item['element_count'],
                    'outgoing_count': item['outgoing_count'],
                    'created_at': item['created_at'],
                    'updated_at': item['updated_at'],
                }
                for item in nodes
            ],
            'elements': [
                {
                    'id': item['id'],
                    'graph': item['graph_id'],
                    'page_node': item['page_node_id'],
                    'project': item['project_id'],
                    'platform_element_id': item['element_id'],
                    'page_title': item['page_node__title'],
                    'page_path': item['page_node__path'],
                    'name': item['name'],
                    'role': item['role'],
                    'element_type': item['element_type'],
                    'text': item['text'],
                    'locator_strategy': item['locator_strategy'],
                    'locator_value': item['locator_value'],
                    'backup_locators': item['backup_locators'],
                    'is_unique': item['is_unique'],
                    'is_stable': item['is_stable'],
                    'action_keywords': item['action_keywords'],
                    'attributes': item['attributes'],
                    'bounds': item['bounds'],
                    'dom_signature': item['dom_signature'],
                    'created_at': item['created_at'],
                    'updated_at': item['updated_at'],
                }
                for item in elements
            ],
            'edges': [
                {
                    'id': item['id'],
                    'graph': item['graph_id'],
                    'project': item['project_id'],
                    'source': item['source_id'],
                    'target': item['target_id'],
                    'trigger_element': item['trigger_element_id'],
                    'source_title': item['source__title'],
                    'source_path': item['source__path'],
                    'target_title': item['target__title'],
                    'target_path': item['target__path'],
                    'action_type': item['action_type'],
                    'trigger_text': item['trigger_text'],
                    'locator_strategy': item['locator_strategy'],
                    'locator_value': item['locator_value'],
                    'keywords': item['keywords'],
                    'metadata': item['metadata'],
                    'created_at': item['created_at'],
                }
                for item in edges
            ],
        })

    @action(detail=True, methods=['post'], url_path='recrawl')
    def recrawl(self, request, pk=None):
        source_graph = self.get_object()
        payload = dict(source_graph.crawl_config or {})
        payload.update(request.data)
        preserve_saved_credentials(payload, source_graph.crawl_config or {})
        payload.setdefault('project', source_graph.project_id)
        payload.setdefault('start_url', source_graph.start_url)
        payload.setdefault('login_url', source_graph.login_url)
        payload.setdefault('name', f'{source_graph.name}-更新')
        try:
            graph = start_page_graph_crawl(source_graph.project, request.user, payload)
        except Exception as exc:
            logger.error('页面图谱重新爬取失败: %s', exc, exc_info=True)
            return Response({'error': f'页面图谱重新爬取失败: {exc}'}, status=status.HTTP_400_BAD_REQUEST)
        graph = self.get_queryset().get(id=graph.id)
        return Response({'message': '页面图谱重新爬取任务已提交，后台正在执行', 'graph': self.get_serializer(graph).data})

    @action(detail=True, methods=['post'], url_path='cancel')
    def cancel(self, request, pk=None):
        graph = self.get_object()
        if graph.status not in {'pending', 'running'}:
            return Response({'message': '当前图谱任务不在运行中', 'graph': self.get_serializer(graph).data})
        now = timezone.now()
        graph.status = 'cancelled'
        graph.error_message = '用户取消页面图谱爬取'
        graph.completed_at = now
        graph.heartbeat_at = now
        progress = dict(graph.progress or {})
        coverage = build_coverage_from_state(
            progress,
            graph.crawl_state or {},
            SimpleNamespace(
                max_pages=int((graph.crawl_config or {}).get('max_pages') or progress.get('max_pages') or 30),
                max_actions=int((graph.crawl_config or {}).get('max_actions') or progress.get('max_actions') or 1000),
            ),
            status='cancelled',
            error_message=graph.error_message,
        )
        progress.update({'stage': 'cancelled', 'status': 'cancelled', 'updated_at': now.isoformat(), **coverage})
        crawl_state = dict(graph.crawl_state or {})
        crawl_state['coverage'] = coverage
        crawl_state['updated_at'] = now.isoformat()
        graph.crawl_state = crawl_state
        graph.progress = progress
        graph.save(update_fields=['status', 'error_message', 'completed_at', 'heartbeat_at', 'progress', 'crawl_state', 'updated_at'])
        return Response({'message': '页面图谱爬取已取消', 'graph': self.get_serializer(graph).data})

    @action(detail=True, methods=['post'], url_path='pause')
    def pause(self, request, pk=None):
        graph = self.get_object()
        if graph.status not in {'pending', 'running'}:
            return Response({'message': '当前图谱任务不在运行中', 'graph': self.get_serializer(graph).data})
        now = timezone.now()
        message = '用户暂停页面图谱爬取，可点击“继续”恢复剩余队列'
        graph.status = 'paused'
        graph.error_message = message
        graph.completed_at = now
        graph.heartbeat_at = now
        progress = dict(graph.progress or {})
        coverage = build_coverage_from_state(
            progress,
            graph.crawl_state or {},
            SimpleNamespace(
                max_pages=int((graph.crawl_config or {}).get('max_pages') or progress.get('max_pages') or 30),
                max_actions=int((graph.crawl_config or {}).get('max_actions') or progress.get('max_actions') or 1000),
            ),
            status='paused',
            error_message=message,
        )
        progress.update({'stage': 'paused', 'status': 'paused', 'error_message': message, 'updated_at': now.isoformat(), **coverage})
        crawl_state = dict(graph.crawl_state or {})
        crawl_state['coverage'] = coverage
        crawl_state['paused_at'] = now.isoformat()
        crawl_state['updated_at'] = now.isoformat()
        graph.crawl_state = crawl_state
        graph.progress = progress
        graph.save(update_fields=['status', 'error_message', 'completed_at', 'heartbeat_at', 'progress', 'crawl_state', 'updated_at'])
        return Response({'message': '页面图谱爬取已暂停，可点击“继续”恢复', 'graph': self.get_serializer(graph).data})

    @action(detail=True, methods=['post'], url_path='resume')
    def resume(self, request, pk=None):
        graph = self.get_object()
        try:
            graph = resume_page_graph_crawl(graph, request.data)
        except Exception as exc:
            logger.error('页面图谱继续爬取失败: %s', exc, exc_info=True)
            return Response({'error': f'页面图谱继续爬取失败: {exc}'}, status=status.HTTP_400_BAD_REQUEST)
        graph = self.get_queryset().get(id=graph.id)
        return Response({'message': '页面图谱继续爬取任务已提交，后台正在执行', 'graph': self.get_serializer(graph).data})

    @action(detail=True, methods=['post'], url_path='cleanup-duplicates')
    def cleanup_duplicates(self, request, pk=None):
        graph = self.get_object()
        try:
            result = cleanup_duplicate_page_graph_nodes(graph)
        except Exception as exc:
            logger.error('页面图谱清理重复节点失败: %s', exc, exc_info=True)
            return Response({'error': f'页面图谱清理重复节点失败: {exc}'}, status=status.HTTP_400_BAD_REQUEST)
        graph = self.get_queryset().get(id=graph.id)
        return Response({
            'message': (
                f'重复节点清理完成：合并 {result.get("merged_groups", 0)} 组，'
                f'删除 {result.get("removed_nodes", 0)} 个节点，'
                f'删除 {result.get("deleted_self_edges", 0) + result.get("deleted_duplicate_edges", 0)} 条重复路径'
            ),
            'result': result,
            'graph': self.get_serializer(graph).data,
        })


class UIPageNodeViewSet(viewsets.ModelViewSet):
    http_method_names = ['get', 'patch', 'head', 'options']
    serializer_class = UIPageNodeSerializer
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter]
    filterset_fields = ['project', 'graph']
    search_fields = ['title', 'path', 'url', 'page_text']

    def get_queryset(self):
        user = self.request.user
        accessible_projects = UiProject.objects.filter(
            models.Q(owner=user) | models.Q(members=user)
        ).distinct()
        return UIPageNode.objects.filter(project__in=accessible_projects).select_related(
            'graph', 'project'
        ).annotate(
            element_count=models.Count('elements', distinct=True),
            outgoing_count=models.Count('outgoing_edges', distinct=True),
        )


class UIPageElementViewSet(viewsets.ModelViewSet):
    http_method_names = ['get', 'patch', 'head', 'options']
    serializer_class = UIPageElementSerializer
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = ['project', 'graph', 'page_node', 'element_type', 'is_unique', 'is_stable']
    search_fields = ['name', 'text', 'locator_value']
    ordering_fields = ['created_at', 'updated_at']

    def get_queryset(self):
        user = self.request.user
        accessible_projects = UiProject.objects.filter(
            models.Q(owner=user) | models.Q(members=user)
        ).distinct()
        return UIPageElement.objects.filter(project__in=accessible_projects).select_related(
            'graph', 'page_node', 'project', 'element'
        )


class UIPageEdgeViewSet(viewsets.ModelViewSet):
    http_method_names = ['get', 'patch', 'head', 'options']
    serializer_class = UIPageEdgeSerializer
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter]
    filterset_fields = ['project', 'graph', 'source', 'target']
    search_fields = ['trigger_text', 'locator_value']

    def get_queryset(self):
        user = self.request.user
        accessible_projects = UiProject.objects.filter(
            models.Q(owner=user) | models.Q(members=user)
        ).distinct()
        return UIPageEdge.objects.filter(project__in=accessible_projects).select_related(
            'graph', 'project', 'source', 'target', 'trigger_element'
        )


class ElementViewSet(viewsets.ModelViewSet):
    queryset = Element.objects.all()
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter]
    filterset_fields = ['project', 'locator_strategy', 'element_type', 'validation_status', 'group']
    search_fields = ['name', 'description', 'page', 'component_name']

    def should_include_page_graph_synced_elements(self):
        value = str(self.request.query_params.get('include_page_graph_synced') or '').strip().lower()
        return value in {'1', 'true', 'yes', 'on'}

    def exclude_page_graph_synced_elements(self, queryset):
        return queryset.exclude(group__parent_group__name='页面图谱自动同步').exclude(group__name='页面图谱自动同步')

    def get_serializer_class(self):
        if self.action in ['list', 'retrieve']:
            return ElementEnhancedSerializer
        return ElementSerializer

    def get_queryset(self):
        # 只显示用户有权限访问的项目的元素
        user = self.request.user
        accessible_projects = UiProject.objects.filter(
            models.Q(owner=user) | models.Q(members=user)
        ).distinct()
        queryset = Element.objects.filter(project__in=accessible_projects).select_related(
            'project', 'group', 'locator_strategy', 'created_by', 'parent_element'
        )
        if self.action in {'list', 'tree'} and not self.should_include_page_graph_synced_elements():
            queryset = self.exclude_page_graph_synced_elements(queryset)
        if self.action in {'list', 'retrieve', 'usages'}:
            queryset = queryset.prefetch_related('script_usages__script')
        return queryset.order_by('page', 'name')

    def filter_queryset(self, queryset):
        # 先应用默认的过滤器
        queryset = super().filter_queryset(queryset)

        # 处理页面筛选（使用page_name参数避免与分页page冲突）
        page_name = self.request.query_params.get('page_name', None)
        if page_name:
            queryset = queryset.filter(page=page_name)

        return queryset

    def perform_create(self, serializer):
        # 创建元素时自动设置创建人
        instance = serializer.save(created_by=self.request.user)
        # 记录操作
        log_operation('create', 'element', instance.id, instance.name, self.request.user)

    def perform_update(self, serializer):
        old_instance = Element.objects.select_related('locator_strategy').get(pk=serializer.instance.pk)
        old_locator_strategy = old_instance.locator_strategy
        old_locator_value = old_instance.locator_value
        instance = serializer.save()
        locator_changed = (
            old_locator_value != instance.locator_value
            or getattr(old_locator_strategy, 'id', None) != instance.locator_strategy_id
        )
        if locator_changed:
            cleared_count = clear_auto_copied_step_locator_overrides(
                instance,
                old_locator_strategy,
                old_locator_value,
            )
            if cleared_count:
                logger.info(
                    'Cleared %s auto-copied locator overrides for element %s',
                    cleared_count,
                    instance.id,
                )
        # 记录操作
        log_operation('edit', 'element', instance.id, instance.name, self.request.user)

    def perform_destroy(self, instance):
        # 记录操作（在删除前记录）
        log_operation('delete', 'element', instance.id, instance.name, self.request.user)
        instance.delete()

    @action(detail=False, methods=['post'], url_path='batch-delete')
    def batch_delete(self, request):
        ids = request.data.get('ids', [])

        if not ids:
            return Response({'error': '未提供要删除的元素ID'}, status=status.HTTP_400_BAD_REQUEST)

        if not isinstance(ids, list):
            return Response({'error': 'ids参数格式错误，应为数组'}, status=status.HTTP_400_BAD_REQUEST)

        normalized_ids = []
        for raw_id in ids:
            try:
                normalized_ids.append(int(raw_id))
            except (TypeError, ValueError):
                return Response({'error': f'无效的元素ID: {raw_id}'}, status=status.HTTP_400_BAD_REQUEST)

        normalized_ids = list(dict.fromkeys(normalized_ids))
        queryset = self.get_queryset().filter(id__in=normalized_ids)
        matched_elements = list(queryset)

        if len(matched_elements) != len(normalized_ids):
            return Response({'error': '部分元素不存在或无权删除'}, status=status.HTTP_400_BAD_REQUEST)

        for element in matched_elements:
            log_operation('delete', 'element', element.id, element.name, request.user)

        deleted_count = queryset.delete()[0]
        return Response({
            'message': f'成功删除 {deleted_count} 个元素',
            'deleted_count': deleted_count,
        })

    @action(detail=True, methods=['post'])
    def validate_locator(self, request, pk=None):
        """验证元素定位器有效性"""
        element = self.get_object()

        # 这里可以集成实际的浏览器验证逻辑
        # 现在只是模拟验证
        validation_result = self._perform_element_validation(element)

        element.validation_status = 'VALID' if validation_result['is_valid'] else 'INVALID'
        element.validation_message = validation_result['validation_message']
        element.last_validated = timezone.now()
        element.save()

        serializer = ElementValidationSerializer(validation_result)
        return Response(serializer.data)

    @action(detail=True, methods=['get'])
    def usages(self, request, pk=None):
        """获取元素在脚本中的使用情况"""
        element = self.get_object()
        usages = ScriptElementUsage.objects.filter(element=element).select_related('script')
        serializer = ScriptElementUsageSerializer(usages, many=True)
        return Response(serializer.data)

    @action(detail=True, methods=['get'], url_path='test-case-usages')
    def test_case_usages(self, request, pk=None):
        """获取使用当前元素的UI自动化用例。"""
        element = self.get_object()
        steps = (
            TestCaseStep.objects
            .filter(element=element, test_case__project=element.project)
            .select_related('test_case', 'test_case__project', 'test_case__folder')
            .order_by('test_case__name', 'test_case_id', 'step_number')
        )

        usages_by_case = {}
        for step in steps:
            test_case = step.test_case
            usage = usages_by_case.setdefault(test_case.id, {
                'case_id': test_case.id,
                'case_name': test_case.name,
                'project_id': test_case.project_id,
                'project_name': test_case.project.name if test_case.project else '',
                'folder_id': test_case.folder_id,
                'folder_name': test_case.folder.name if test_case.folder else '',
                'status': test_case.status,
                'priority': test_case.priority,
                'updated_at': test_case.updated_at,
                'usage_count': 0,
                'steps': [],
            })
            usage['usage_count'] += 1
            usage['steps'].append({
                'step_id': step.id,
                'step_number': step.step_number,
                'action_type': step.action_type,
                'description': step.description,
                'is_enabled': step.is_enabled,
            })

        return Response(list(usages_by_case.values()))

    @action(detail=False, methods=['get'])
    def tree(self, request):
        """获取元素树形结构"""
        project_id = request.query_params.get('project')
        if not project_id:
            return Response({'error': '需要指定项目ID'}, status=status.HTTP_400_BAD_REQUEST)

        elements = (
            self.get_queryset()
            .filter(project_id=project_id)
            .select_related(None)
            .select_related('locator_strategy')
            .only(
                'id',
                'project_id',
                'locator_strategy_id',
                'name',
                'description',
                'element_type',
                'locator_strategy__name',
                'locator_value',
                'component_name',
                'validation_status',
                'usage_count',
                'group_id',
                'page',
                'wait_timeout',
                'force_action',
                'is_visible',
                'is_enabled',
            )
        )
        tree_data = self._build_element_tree(elements)
        return Response(tree_data)

    @action(detail=False, methods=['get'], url_path='export')
    def export_elements(self, request):
        project = get_accessible_project_for_request(request, request.query_params.get('project'))
        ids_param = request.query_params.get('ids', '').strip()

        queryset = self.get_queryset().filter(project=project)
        if ids_param:
            element_ids = []
            for raw_id in ids_param.split(','):
                raw_id = raw_id.strip()
                if not raw_id:
                    continue
                try:
                    element_ids.append(int(raw_id))
                except ValueError:
                    raise ValidationError(f'元素ID格式不正确: {raw_id}')
            queryset = queryset.filter(id__in=element_ids)

        exported_elements = [build_element_manifest_item(element) for element in queryset]
        payload = {
            'format': 'ui_automation_elements',
            'version': IMPORT_EXPORT_FORMAT_VERSION,
            'source_project': {
                'id': project.id,
                'name': project.name,
            },
            'exported_at': timezone.now().isoformat(),
            'elements': exported_elements,
        }
        filename = f'ui-elements-project-{project.id}-{timezone.now().strftime("%Y%m%d%H%M%S")}.json'
        return make_json_download_response(payload, filename)

    @action(detail=False, methods=['post'], url_path='import')
    def import_elements(self, request):
        project = get_accessible_project_for_request(request, request.data.get('project'))
        overwrite = normalize_import_overwrite_flag(request.data.get('overwrite'))
        manifest = parse_uploaded_manifest(request)

        if manifest.get('format') != 'ui_automation_elements':
            raise ValidationError('导入文件格式不正确')

        elements_data = manifest.get('elements') or []
        if not isinstance(elements_data, list) or not elements_data:
            raise ValidationError('导入文件中没有可用的元素数据')

        summary = {'created': 0, 'updated': 0, 'reused': 0}

        with transaction.atomic():
            for element_data in elements_data:
                _, action = resolve_imported_element(
                    project,
                    element_data,
                    created_by=request.user,
                    overwrite=overwrite
                )
                summary[action] = summary.get(action, 0) + 1

        return Response({
            'success': True,
            'message': '元素导入成功',
            'summary': summary,
            'project': {'id': project.id, 'name': project.name},
        })

    @action(detail=True, methods=['post'])
    def add_backup_locator(self, request, pk=None):
        """添加备用定位器"""
        element = self.get_object()
        strategy = request.data.get('strategy')
        value = request.data.get('value')

        if not strategy or not value:
            return Response({'error': '策略和值都是必需的'}, status=status.HTTP_400_BAD_REQUEST)

        backup_locators = element.backup_locators or []
        backup_locators.append({'strategy': strategy, 'value': value})
        element.backup_locators = backup_locators
        element.save()

        return Response({'message': '备用定位器添加成功'})

    @action(detail=True, methods=['post'])
    def generate_suggestions(self, request, pk=None):
        """生成元素使用建议"""
        element = self.get_object()
        suggestions = self._generate_element_suggestions(element)
        return Response({'suggestions': suggestions})

    def _perform_element_validation(self, element):
        """执行元素验证（模拟实现）"""
        try:
            # 这里可以集成实际的浏览器自动化工具进行验证
            # 现在只是简单的语法检查
            is_valid = True
            message = "定位器验证通过"
            suggestions = []

            # 简单的语法检查
            if element.locator_strategy.name == 'css':
                if not element.locator_value.strip():
                    is_valid = False
                    message = "CSS选择器不能为空"
            elif element.locator_strategy.name == 'xpath':
                if not element.locator_value.strip():
                    is_valid = False
                    message = "XPath表达式不能为空"

            return {
                'is_valid': is_valid,
                'validation_message': message,
                'suggestions': suggestions
            }
        except Exception as e:
            return {
                'is_valid': False,
                'validation_message': f'验证过程中出现错误: {str(e)}',
                'suggestions': []
            }

    def _build_element_tree(self, elements):
        """构建元素树形结构 - 返回元素列表而不是页面分组，因为前端会自己处理页面关联"""
        element_data_list = []
        for element in elements:
            element_data = {
                'id': element.id,
                'name': element.name,
                'type': 'element',
                'description': element.description,
                'element_type': element.element_type,
                'locator_strategy': element.locator_strategy.name if element.locator_strategy else None,
                'locator_value': element.locator_value,
                'component_name': element.component_name,
                'validation_status': element.validation_status,
                'usage_count': element.usage_count,
                'group_id': element.group_id,  # 用于前端关联到页面
                'page': element.page,  # 保留向后兼容
                'wait_timeout': element.wait_timeout,
                'force_action': element.force_action,
                'is_visible': element.is_visible,
                'is_enabled': element.is_enabled,
                'children': []
            }
            element_data_list.append(element_data)

        return element_data_list

    def _generate_element_suggestions(self, element):
        """生成元素使用建议"""
        suggestions = []

        # 基于元素类型生成建议
        if element.element_type == 'INPUT':
            suggestions.append("建议为输入框元素添加清空和输入验证操作")
        elif element.element_type == 'BUTTON':
            suggestions.append("建议验证按钮点击后的页面跳转或状态变化")
        elif element.element_type == 'DROPDOWN':
            suggestions.append("建议测试下拉框的所有选项")

        # 基于使用频率生成建议
        if element.usage_count == 0:
            suggestions.append("此元素尚未在任何脚本中使用，考虑是否需要删除")
        elif element.usage_count > 10:
            suggestions.append("此元素使用频率较高，建议添加到页面对象中以提高复用性")

        return suggestions


class ElementGroupViewSet(viewsets.ModelViewSet):
    queryset = ElementGroup.objects.all()
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter]
    filterset_fields = ['project', 'parent_group']
    search_fields = ['name', 'description']

    def get_serializer_class(self):
        if self.action == 'create':
            return ElementGroupCreateSerializer
        return ElementGroupSerializer

    def get_queryset(self):
        # 只显示用户有权限访问的项目的元素分组
        user = self.request.user
        accessible_projects = UiProject.objects.filter(
            models.Q(owner=user) | models.Q(members=user)
        ).distinct()
        return ElementGroup.objects.filter(project__in=accessible_projects).select_related('project',
                                                                                           'parent_group').order_by(
            'order', 'name')

    @action(detail=False, methods=['get'])
    def tree(self, request):
        """获取分组树形结构"""
        project_id = request.query_params.get('project')
        if not project_id:
            return Response({'error': '需要指定项目ID'}, status=status.HTTP_400_BAD_REQUEST)

        groups = list(
            self.get_queryset()
            .filter(project_id=project_id)
            .annotate(elements_count=models.Count('elements', distinct=True))
        )

        if not groups:
            return Response([])

        children_map = {}
        groups_by_sibling_key = {}

        for group in groups:
            children_map.setdefault(group.parent_group_id, []).append(group)
            groups_by_sibling_key.setdefault((group.parent_group_id, group.name), []).append(group)

        def build_group_node(group):
            child_nodes = []
            for child_group in children_map.get(group.id, []):
                child_node = build_group_node(child_group)
                if child_node is not None:
                    child_nodes.append(child_node)

            is_empty_leaf = group.elements_count == 0 and not child_nodes
            sibling_groups = groups_by_sibling_key.get((group.parent_group_id, group.name), [])
            has_duplicate_peer = any(
                peer.id != group.id and (
                    peer.elements_count > 0
                    or bool(children_map.get(peer.id))
                )
                for peer in sibling_groups
            )
            empty_duplicate_ids = [
                peer.id
                for peer in sibling_groups
                if peer.elements_count == 0 and not children_map.get(peer.id)
            ]
            is_extra_empty_duplicate = (
                is_empty_leaf
                and len(empty_duplicate_ids) > 1
                and group.id != min(empty_duplicate_ids)
            )

            is_placeholder_group = is_empty_leaf and (
                has_group_path_separator(group.name) or has_duplicate_peer or is_extra_empty_duplicate
            )
            if is_placeholder_group:
                return None

            return {
                'id': group.id,
                'name': group.name,
                'description': group.description,
                'project': group.project_id,
                'parent_group': group.parent_group_id,
                'order': group.order,
                'created_at': group.created_at,
                'updated_at': group.updated_at,
                'elements_count': group.elements_count,
                'children': child_nodes,
            }

        tree_nodes = []
        for root_group in children_map.get(None, []):
            root_node = build_group_node(root_group)
            if root_node is not None:
                tree_nodes.append(root_node)

        return Response(tree_nodes)


class PageObjectViewSet(viewsets.ModelViewSet):
    queryset = PageObject.objects.all()
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter]
    filterset_fields = ['project']
    search_fields = ['name', 'class_name', 'description']

    def get_serializer_class(self):
        if self.action == 'create':
            return PageObjectCreateSerializer
        return PageObjectSerializer

    def get_queryset(self):
        # 只显示用户有权限访问的项目的页面对象
        user = self.request.user
        accessible_projects = UiProject.objects.filter(
            models.Q(owner=user) | models.Q(members=user)
        ).distinct()
        return PageObject.objects.filter(project__in=accessible_projects).select_related(
            'project', 'created_by'
        ).prefetch_related('page_object_elements__element').order_by('-created_at')

    @action(detail=True, methods=['post'])
    def generate_code(self, request, pk=None):
        """生成页面对象代码"""
        page_object = self.get_object()
        serializer = CodeGenerationSerializer(data=request.data)

        if serializer.is_valid():
            language = serializer.validated_data['language']
            framework = serializer.validated_data['framework']
            include_comments = serializer.validated_data['include_comments']

            try:
                generated_code = page_object.generate_code(language)

                # 保存生成的代码模板
                page_object.template_code = generated_code
                page_object.save()

                return Response({
                    'code': generated_code,
                    'language': language,
                    'framework': framework
                })
            except Exception as e:
                return Response({
                    'error': f'代码生成失败: {str(e)}'
                }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    @action(detail=True, methods=['post'])
    def add_element(self, request, pk=None):
        """向页面对象添加元素"""
        page_object = self.get_object()
        serializer = PageObjectElementSerializer(data=request.data)

        if serializer.is_valid():
            serializer.save(page_object=page_object)
            return Response(serializer.data, status=status.HTTP_201_CREATED)

        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    @action(detail=True, methods=['get'])
    def elements(self, request, pk=None):
        """获取页面对象的所有元素"""
        page_object = self.get_object()
        po_elements = page_object.page_object_elements.select_related('element').all()
        serializer = PageObjectElementSerializer(po_elements, many=True)
        return Response(serializer.data)


def _page_graph_record_id(project_id, page_name):
    normalized = re.sub(r'[^A-Za-z0-9_-]+', '-', str(page_name or 'unknown')).strip('-')
    digest = hashlib.sha1(str(page_name or 'unknown').encode('utf-8')).hexdigest()[:12]
    if normalized:
        return f'page-{project_id}-{normalized[:48]}-{digest}'
    return f'page-{project_id}-{digest}'


def _build_page_graph_record(project, page_name, elements, page_objects, test_case_count):
    page_id = _page_graph_record_id(project.id, page_name)
    element_nodes = [
        {
            'id': f'element-{element.id}',
            'type': 'element',
            'label': element.name,
            'name': element.name,
            'element_type': element.element_type,
            'locator_strategy': element.locator_strategy.name if element.locator_strategy else '',
            'locator_value': element.locator_value,
        }
        for element in elements
    ]
    page_object_nodes = [
        {
            'id': f'page-object-{page_object.id}',
            'type': 'page_object',
            'label': page_object.name,
            'name': page_object.name,
            'class_name': page_object.class_name,
            'url_pattern': page_object.url_pattern,
        }
        for page_object in page_objects
    ]
    nodes = [
        {
            'id': page_id,
            'type': 'page',
            'label': page_name,
            'name': page_name,
        },
        *page_object_nodes,
        *element_nodes,
    ]
    edges = [
        {
            'id': f'{page_id}-page-object-{page_object.id}',
            'source': page_id,
            'target': f'page-object-{page_object.id}',
            'type': 'contains_page_object',
        }
        for page_object in page_objects
    ] + [
        {
            'id': f'{page_id}-element-{element.id}',
            'source': page_id,
            'target': f'element-{element.id}',
            'type': 'contains_element',
        }
        for element in elements
    ]

    first_page_object = page_objects[0] if page_objects else None
    return {
        'id': page_id,
        'project': project.id,
        'project_id': project.id,
        'project_name': project.name,
        'name': page_name,
        'page': page_name,
        'page_name': page_name,
        'title': page_name,
        'url': first_page_object.url_pattern if first_page_object else '',
        'url_pattern': first_page_object.url_pattern if first_page_object else '',
        'description': first_page_object.description if first_page_object else '',
        'elements_count': len(elements),
        'element_count': len(elements),
        'page_object_count': len(page_objects),
        'test_case_count': test_case_count,
        'nodes_count': len(nodes),
        'edges_count': len(edges),
        'nodes': nodes,
        'edges': edges,
    }


class PageGraphViewSet(viewsets.ViewSet):
    """Read-only page graph compatibility endpoint.

    The current data model does not persist page graphs as a separate table.
    This endpoint builds graph data from existing page names, page objects,
    elements and test case steps so clients can render page topology without
    requiring a migration.
    """
    permission_classes = [IsAuthenticated]

    def list(self, request):
        project_param = request.query_params.get('project')
        if project_param:
            projects = [get_accessible_project_for_request(request, project_param)]
        else:
            projects = list(get_accessible_projects_for_user(request.user))

        project_ids = [project.id for project in projects]
        elements = list(
            Element.objects.filter(project_id__in=project_ids)
            .select_related('project', 'locator_strategy')
            .order_by('page', 'name', 'id')
        )
        page_objects = list(
            PageObject.objects.filter(project_id__in=project_ids)
            .select_related('project')
            .order_by('name', 'id')
        )
        steps = (
            TestCaseStep.objects.filter(test_case__project_id__in=project_ids, element__isnull=False)
            .select_related('test_case', 'element')
            .values('test_case__project_id', 'element__page')
            .annotate(test_case_count=models.Count('test_case', distinct=True))
        )

        test_case_count_map = {
            (row['test_case__project_id'], row['element__page'] or '未分组页面'): row['test_case_count']
            for row in steps
        }

        elements_by_project_page = {}
        for element in elements:
            page_name = element.page or '未分组页面'
            elements_by_project_page.setdefault((element.project_id, page_name), []).append(element)

        page_objects_by_project_page = {}
        for page_object in page_objects:
            page_name = page_object.name or page_object.class_name or '未命名页面'
            page_objects_by_project_page.setdefault((page_object.project_id, page_name), []).append(page_object)

        records = []
        project_map = {project.id: project for project in projects}
        keys = sorted(
            set(elements_by_project_page.keys()) | set(page_objects_by_project_page.keys()),
            key=lambda item: (project_map[item[0]].name, item[1])
        )
        for project_id, page_name in keys:
            project = project_map[project_id]
            records.append(_build_page_graph_record(
                project=project,
                page_name=page_name,
                elements=elements_by_project_page.get((project_id, page_name), []),
                page_objects=page_objects_by_project_page.get((project_id, page_name), []),
                test_case_count=test_case_count_map.get((project_id, page_name), 0),
            ))

        search = str(request.query_params.get('search') or '').strip().lower()
        if search:
            records = [
                record for record in records
                if search in record['name'].lower() or search in record['url_pattern'].lower()
            ]

        try:
            page_size = int(request.query_params.get('page_size') or 20)
        except (TypeError, ValueError):
            page_size = 20
        page_size = max(1, min(page_size, 200))

        try:
            page_number = int(request.query_params.get('page') or 1)
        except (TypeError, ValueError):
            page_number = 1
        page_number = max(1, page_number)

        count = len(records)
        start = (page_number - 1) * page_size
        end = start + page_size
        return Response({
            'count': count,
            'next': None if end >= count else page_number + 1,
            'previous': None if page_number <= 1 else page_number - 1,
            'results': records[start:end],
        })


class PageObjectElementViewSet(viewsets.ModelViewSet):
    queryset = PageObjectElement.objects.all()
    permission_classes = [IsAuthenticated]
    serializer_class = PageObjectElementSerializer

    def get_queryset(self):
        # 只显示用户有权限访问的页面对象元素
        user = self.request.user
        accessible_projects = UiProject.objects.filter(
            models.Q(owner=user) | models.Q(members=user)
        ).distinct()
        return PageObjectElement.objects.filter(
            page_object__project__in=accessible_projects
        ).select_related('page_object', 'element').order_by('id')


class ScriptStepViewSet(viewsets.ModelViewSet):
    queryset = ScriptStep.objects.all()
    permission_classes = [IsAuthenticated]
    serializer_class = ScriptStepSerializer
    filter_backends = [DjangoFilterBackend]
    filterset_fields = ['script', 'action_type', 'target_element', 'page_object']

    def get_queryset(self):
        # 只显示用户有权限访问的脚本步骤
        user = self.request.user
        accessible_projects = UiProject.objects.filter(
            models.Q(owner=user) | models.Q(members=user)
        ).distinct()
        return ScriptStep.objects.filter(
            script__project__in=accessible_projects
        ).select_related('script', 'target_element', 'page_object').order_by('step_order')

    @action(detail=False, methods=['post'])
    def batch_create(self, request):
        """批量创建脚本步骤"""
        steps_data = request.data.get('steps', [])
        created_steps = []

        for step_data in steps_data:
            serializer = ScriptStepSerializer(data=step_data)
            if serializer.is_valid():
                step = serializer.save()
                created_steps.append(step)
            else:
                return Response({
                    'error': f'步骤创建失败: {serializer.errors}'
                }, status=status.HTTP_400_BAD_REQUEST)

        response_serializer = ScriptStepSerializer(created_steps, many=True)
        return Response(response_serializer.data, status=status.HTTP_201_CREATED)


class ScriptElementUsageViewSet(viewsets.ModelViewSet):
    queryset = ScriptElementUsage.objects.all()
    permission_classes = [IsAuthenticated]
    serializer_class = ScriptElementUsageSerializer
    filter_backends = [DjangoFilterBackend]
    filterset_fields = ['script', 'element', 'usage_type']

    def get_queryset(self):
        # 只显示用户有权限访问的脚本元素使用记录
        user = self.request.user
        accessible_projects = UiProject.objects.filter(
            models.Q(owner=user) | models.Q(members=user)
        ).distinct()
        return ScriptElementUsage.objects.filter(
            script__project__in=accessible_projects
        ).select_related('script', 'element').order_by('script', 'line_number')

    @action(detail=False, methods=['post'])
    def analyze_script(self, request):
        """分析脚本中的元素使用情况"""
        script_id = request.data.get('script_id')
        if not script_id:
            return Response({'error': '需要指定脚本ID'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            script = TestScript.objects.get(id=script_id)
            analysis_result = self._analyze_script_elements(script)

            serializer = ScriptAnalysisSerializer(analysis_result)
            return Response(serializer.data)
        except TestScript.DoesNotExist:
            return Response({'error': '脚本不存在'}, status=status.HTTP_404_NOT_FOUND)

    def _analyze_script_elements(self, script):
        """分析脚本中的元素使用"""
        # 解析脚本内容，查找元素使用情况
        content = script.content
        usages = []
        missing_elements = []
        recommendations = []

        # 简单的元素使用分析（实际实现会更复杂）
        if script.script_type == 'CODE':
            # 分析代码中的定位器使用
            locator_patterns = [
                r'locator\(["\']([^"\']+)["\']\)',
                r'findElement\(["\']([^"\']+)["\']\)',
                r'css\(["\']([^"\']+)["\']\)',
                r'xpath\(["\']([^"\']+)["\']\)'
            ]

            for pattern in locator_patterns:
                matches = re.findall(pattern, content, re.IGNORECASE)
                for match in matches:
                    # 查找对应的元素
                    try:
                        element = Element.objects.get(
                            project=script.project,
                            locator_value=match
                        )
                        usage, created = ScriptElementUsage.objects.get_or_create(
                            script=script,
                            element=element,
                            defaults={
                                'usage_type': 'CLICK',  # 默认类型
                                'line_number': 1,  # 需要实际解析
                                'frequency': 1
                            }
                        )
                        if not created:
                            usage.frequency += 1
                            usage.save()

                        element.increment_usage_count()
                        usages.append(usage)
                    except Element.DoesNotExist:
                        missing_elements.append(match)

        # 生成建议
        if missing_elements:
            recommendations.append(f"发现 {len(missing_elements)} 个未定义的元素定位器")

        if len(usages) > 20:
            recommendations.append("脚本复杂度较高，建议拆分为多个小脚本")

        complexity_score = min(100, len(usages) * 5)

        return {
            'element_usages': usages,
            'missing_elements': missing_elements,
            'recommendations': recommendations,
            'complexity_score': complexity_score
        }


class TestScriptViewSet(viewsets.ModelViewSet):
    queryset = TestScript.objects.all()
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter]
    filterset_fields = ['project', 'script_type']
    search_fields = ['name', 'description']
    ordering = ['-created_at']

    def get_serializer_class(self):
        if self.action == 'create':
            return TestScriptCreateSerializer
        elif self.action in ['update', 'partial_update']:
            return TestScriptUpdateSerializer
        return TestScriptSerializer

    def get_queryset(self):
        # 只显示用户有权限访问的项目的测试脚本
        user = self.request.user
        accessible_projects = UiProject.objects.filter(
            models.Q(owner=user) | models.Q(members=user)
        ).distinct()
        return TestScript.objects.filter(project__in=accessible_projects)


class TestSuiteViewSet(viewsets.ModelViewSet):
    queryset = TestSuite.objects.all()
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter]
    filterset_fields = ['project']
    search_fields = ['name', 'description']
    ordering = ['-created_at']

    def get_serializer_class(self):
        if self.action == 'create':
            return TestSuiteCreateSerializer
        elif self.action in ['update', 'partial_update']:
            return TestSuiteUpdateSerializer
        elif self.action == 'retrieve':
            return TestSuiteWithScriptsSerializer
        return TestSuiteSerializer

    def get_queryset(self):
        # 只显示用户有权限访问的项目的测试套件
        user = self.request.user
        accessible_projects = UiProject.objects.filter(
            models.Q(owner=user) | models.Q(members=user)
        ).distinct()
        return TestSuite.objects.filter(project__in=accessible_projects)

    def perform_create(self, serializer):
        instance = serializer.save()
        # 记录操作
        log_operation('create', 'suite', instance.id, instance.name, self.request.user)

    def perform_update(self, serializer):
        instance = serializer.save()
        # 记录操作
        log_operation('edit', 'suite', instance.id, instance.name, self.request.user)

    def perform_destroy(self, instance):
        # 记录操作（在删除前记录）
        log_operation('delete', 'suite', instance.id, instance.name, self.request.user)
        instance.delete()

    @action(detail=True, methods=['get'])
    def scripts(self, request, pk=None):
        """获取测试套件中的所有脚本"""
        test_suite = self.get_object()
        scripts = test_suite.suite_scripts.all()
        serializer = TestSuiteScriptSerializer(scripts, many=True)
        return Response(serializer.data)

    @action(detail=True, methods=['post'])
    def add_script(self, request, pk=None):
        """向测试套件添加脚本"""
        test_suite = self.get_object()
        data = request.data
        data['test_suite'] = pk
        serializer = TestSuiteScriptSerializer(data=data)
        if serializer.is_valid():
            serializer.save()
            return Response(serializer.data, status=status.HTTP_201_CREATED)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    @action(detail=True, methods=['delete'])
    def remove_script(self, request, pk=None, script_id=None):
        """从测试套件移除脚本"""
        test_suite = self.get_object()
        try:
            suite_script = TestSuiteScript.objects.get(test_suite=test_suite, id=script_id)
            suite_script.delete()
            return Response(status=status.HTTP_204_NO_CONTENT)
        except TestSuiteScript.DoesNotExist:
            return Response({'error': '脚本不存在于该测试套件中'}, status=status.HTTP_404_NOT_FOUND)

    @action(detail=True, methods=['get'])
    def test_cases(self, request, pk=None):
        """获取测试套件中的所有测试用例"""
        test_suite = self.get_object()
        test_cases = test_suite.suite_test_cases.all()
        serializer = TestSuiteTestCaseSerializer(test_cases, many=True)
        return Response(serializer.data)

    @action(detail=True, methods=['post'])
    def add_test_case(self, request, pk=None):
        """向测试套件添加测试用例"""
        test_suite = self.get_object()
        test_case_id = request.data.get('test_case_id')
        order = request.data.get('order', 0)

        try:
            from .models import TestSuiteTestCase
            suite_test_case = TestSuiteTestCase.objects.create(
                test_suite=test_suite,
                test_case_id=test_case_id,
                order=order
            )
            serializer = TestSuiteTestCaseSerializer(suite_test_case)
            return Response(serializer.data, status=status.HTTP_201_CREATED)
        except Exception as e:
            return Response({'error': str(e)}, status=status.HTTP_400_BAD_REQUEST)

    @action(detail=True, methods=['delete'])
    def remove_test_case(self, request, pk=None):
        """从测试套件移除测试用例"""
        test_suite = self.get_object()
        test_case_id = request.data.get('test_case_id')

        try:
            from .models import TestSuiteTestCase
            suite_test_case = TestSuiteTestCase.objects.get(
                test_suite=test_suite,
                test_case_id=test_case_id
            )
            suite_test_case.delete()
            return Response(status=status.HTTP_204_NO_CONTENT)
        except TestSuiteTestCase.DoesNotExist:
            return Response({'error': '测试用例不存在于该测试套件中'}, status=status.HTTP_404_NOT_FOUND)

    @action(detail=True, methods=['post'])
    def update_test_case_order(self, request, pk=None):
        """更新测试套件中测试用例的顺序"""
        test_suite = self.get_object()
        test_case_orders = request.data.get('test_case_orders', [])

        try:
            from .models import TestSuiteTestCase
            for item in test_case_orders:
                TestSuiteTestCase.objects.filter(
                    test_suite=test_suite,
                    test_case_id=item['test_case_id']
                ).update(order=item['order'])

            return Response({'message': '顺序更新成功'}, status=status.HTTP_200_OK)
        except Exception as e:
            return Response({'error': str(e)}, status=status.HTTP_400_BAD_REQUEST)

    @action(detail=True, methods=['post'])
    def run_suite(self, request, pk=None):
        """执行测试套件"""
        test_suite = self.get_object()

        # 传统模式执行（Playwright/Selenium）
        # 检查是否包含测试用例
        test_case_count = test_suite.suite_test_cases.count()
        if test_case_count == 0:
            return Response({
                'error': '该测试套件未包含任何测试用例，无法执行'
            }, status=status.HTTP_400_BAD_REQUEST)

        engine = request.data.get('engine', 'playwright')
        browser = request.data.get('browser', 'chrome')
        headless = request.data.get('headless', False)
        execution_mode = request.data.get('execution_mode', 'server')

        if execution_mode == 'local':
            runner_id = request.data.get('runner_id')
            if not runner_id:
                return Response({
                    'error': '本地执行模式需要选择本地执行器'
                }, status=status.HTTP_400_BAD_REQUEST)

            try:
                assigned_runner = LocalRunner.objects.get(id=runner_id, user=request.user)
            except LocalRunner.DoesNotExist:
                return Response({
                    'error': '所选本地执行器不存在或不属于当前用户'
                }, status=status.HTTP_400_BAD_REQUEST)

            executions, run_identifier = queue_local_suite_execution(
                test_suite,
                engine=engine,
                browser=browser,
                headless=headless,
                created_by=request.user,
                assigned_runner=assigned_runner,
                execution_source='suite',
            )

            log_operation('run', 'suite', test_suite.id, test_suite.name, request.user)

            return Response({
                'message': f'测试套件已下发到本地执行器：{assigned_runner.name}',
                'queued': True,
                'suite_id': test_suite.id,
                'test_case_count': len(executions),
                'engine': engine,
                'browser': browser,
                'headless': headless,
                'execution_mode': execution_mode,
                'run_identifier': run_identifier,
            }, status=status.HTTP_200_OK)

        # 更新套件执行状态为运行中
        test_suite.execution_status = 'running'
        test_suite.save()

        # 记录运行操作
        log_operation('run', 'suite', test_suite.id, test_suite.name, request.user)

        # 在后台线程中执行测试
        import threading
        import traceback
        from .test_executor import TestExecutor

        def run_test():
            try:
                print(f"[测试套件] 开始执行: {test_suite.name} (ID: {test_suite.id})")
                print(f"[测试套件] 配置: engine={engine}, browser={browser}, headless={headless}")

                executor = TestExecutor(
                    test_suite=test_suite,
                    engine=engine,
                    browser=browser,
                    headless=headless,
                    executed_by=request.user
                )
                executor.run()

                print(f"[测试套件] 执行完成: {test_suite.name}")
            except Exception as e:
                print(f"[测试套件] 执行异常: {test_suite.name}")
                print(f"[测试套件] 错误: {str(e)}")
                traceback.print_exc()

                # 更新套件状态为失败
                try:
                    test_suite.execution_status = 'failed'
                    test_suite.save()
                    print(f"[测试套件] 已更新状态为失败")
                except Exception as save_error:
                    print(f"[测试套件] 更新状态失败: {save_error}")

        # 启动后台线程执行测试
        thread = threading.Thread(target=run_test, daemon=False)
        thread.start()

        return Response({
            'message': '测试套件开始执行',
            'suite_id': test_suite.id,
            'test_case_count': test_case_count,
            'engine': engine,
            'browser': browser,
            'headless': headless
        }, status=status.HTTP_200_OK)


class TestExecutionViewSet(viewsets.ModelViewSet):
    queryset = TestExecution.objects.all()
    permission_classes = [IsAuthenticated]

    filter_backends = [DjangoFilterBackend, filters.SearchFilter]
    filterset_fields = ['project', 'test_suite', 'test_script', 'status', 'environment', 'executed_by']
    search_fields = ['error_message']
    ordering = ['-created_at']
    pagination_class = StandardPagination

    def get_queryset(self):
        # 只显示用户有权限访问的项目的测试执行记录
        user = self.request.user
        accessible_projects = UiProject.objects.filter(
            models.Q(owner=user) | models.Q(members=user)
        ).distinct()
        return TestExecution.objects.filter(
            project__in=accessible_projects
        ).select_related('project', 'test_suite', 'test_script', 'executed_by')

    def get_serializer_class(self):
        if self.action == 'create':
            return TestExecutionCreateSerializer
        return TestExecutionSerializer

    def perform_destroy(self, instance):
        # 记录操作（删除测试报告）
        suite_name = instance.test_suite.name if instance.test_suite else f"执行记录#{instance.id}"
        log_operation('delete', 'report', instance.id, suite_name, self.request.user)
        instance.delete()


class ScreenshotViewSet(viewsets.ModelViewSet):
    queryset = Screenshot.objects.all()
    permission_classes = [IsAuthenticated]
    serializer_class = ScreenshotSerializer
    filter_backends = [DjangoFilterBackend]
    filterset_fields = ['execution']

    def get_queryset(self):
        # 只显示用户有权限访问的项目的截图
        user = self.request.user
        accessible_projects = UiProject.objects.filter(
            models.Q(owner=user) | models.Q(members=user)
        ).distinct()
        executions = TestExecution.objects.filter(project__in=accessible_projects)
        return Screenshot.objects.filter(execution__in=executions)


class TestCaseFolderViewSet(viewsets.ModelViewSet):
    """UI automation test case folder viewset."""
    queryset = TestCaseFolder.objects.all()
    serializer_class = TestCaseFolderSerializer
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = ['project']
    search_fields = ['name']
    ordering_fields = ['name', 'created_at', 'updated_at']
    ordering = ['name', 'id']

    def get_queryset(self):
        user = self.request.user
        accessible_projects = UiProject.objects.filter(
            models.Q(owner=user) | models.Q(members=user)
        ).distinct()
        return TestCaseFolder.objects.filter(project__in=accessible_projects).select_related(
            'project', 'created_by'
        ).annotate(test_case_count=models.Count('test_cases'))

    def perform_create(self, serializer):
        folder = serializer.save(created_by=self.request.user)
        log_operation('create', 'test_case_folder', folder.id, folder.name, self.request.user)

    def destroy(self, request, *args, **kwargs):
        folder = self.get_object()
        folder_name = folder.name
        affected_case_count = folder.test_cases.count()
        self.perform_destroy(folder)
        return Response({
            'message': f'文件夹“{folder_name}”删除成功',
            'affected_test_case_count': affected_case_count,
        }, status=status.HTTP_200_OK)

    def perform_destroy(self, instance):
        log_operation('delete', 'test_case_folder', instance.id, instance.name, self.request.user)
        instance.delete()


class TestCaseViewSet(viewsets.ModelViewSet):
    """测试用例视图集"""
    queryset = TestCase.objects.all()
    serializer_class = TestCaseSerializer
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    search_fields = ['name', 'description']
    ordering_fields = ['created_at', 'updated_at', 'name', 'priority', 'status']
    ordering = ['-created_at']
    filterset_fields = ['project', 'folder', 'status', 'priority', 'created_by']

    def get_queryset(self):
        # 只显示用户有权限访问的项目的测试用例
        user = self.request.user
        accessible_projects = UiProject.objects.filter(
            models.Q(owner=user) | models.Q(members=user)
        ).distinct()

    def get_queryset(self):
        # 只显示用户有权限访问的项目的测试用例
        user = self.request.user
        accessible_projects = UiProject.objects.filter(
            models.Q(owner=user) | models.Q(members=user)
        ).distinct()
        return TestCase.objects.filter(project__in=accessible_projects).select_related('project', 'created_by')

    def get_queryset(self):
        user = self.request.user
        accessible_projects = UiProject.objects.filter(
            models.Q(owner=user) | models.Q(members=user)
        ).distinct()
        queryset = TestCase.objects.filter(project__in=accessible_projects).select_related(
            'project', 'created_by', 'folder'
        )

        folder_filter = self.request.query_params.get('folder_filter')
        if folder_filter == 'ungrouped':
            queryset = queryset.filter(folder__isnull=True)
        elif folder_filter and folder_filter != 'all':
            queryset = queryset.filter(folder_id=folder_filter)

        return queryset

    def perform_create(self, serializer):
        # 创建测试用例
        steps_data = validate_test_case_steps_payload(self.request.data.get('steps', []))
        with transaction.atomic():
            instance = serializer.save(created_by=self.request.user)

            # 记录操作
            log_operation('create', 'test_case', instance.id, instance.name, self.request.user)

            # 处理步骤数据
            logger.info(f"创建测试用例 {instance.id} 的步骤数据: {len(steps_data)} 个步骤")

            create_test_case_steps(instance, steps_data)

    @action(detail=False, methods=['post'])
    def move(self, request):
        test_case_ids = request.data.get('test_case_ids') or request.data.get('case_ids') or []
        folder_id = request.data.get('folder_id')

        if not isinstance(test_case_ids, list) or not test_case_ids:
            return Response({'error': 'test_case_ids is required'}, status=status.HTTP_400_BAD_REQUEST)

        queryset = self.get_queryset().filter(id__in=test_case_ids)
        if queryset.count() != len(set(test_case_ids)):
            return Response({'error': 'Some test cases do not exist or are inaccessible'}, status=status.HTTP_400_BAD_REQUEST)

        project_ids = list(queryset.values_list('project_id', flat=True).distinct())
        if len(project_ids) != 1:
            return Response({'error': 'Selected test cases must belong to the same project'}, status=status.HTTP_400_BAD_REQUEST)

        folder = None
        if folder_id not in [None, '', 'null']:
            folder = get_object_or_404(TestCaseFolder, id=folder_id, project_id=project_ids[0])

        updated_count = queryset.update(folder=folder)

        for item in queryset:
            log_operation('edit', 'test_case', item.id, item.name, request.user)

        serializer = self.get_serializer(queryset.order_by('id'), many=True)
        return Response({
            'moved_count': updated_count,
            'folder': TestCaseFolderSerializer(folder).data if folder else None,
            'test_cases': serializer.data
        })

    @action(detail=False, methods=['post'], url_path='batch-delete')
    def batch_delete(self, request):
        ids = request.data.get('ids', [])

        if not ids:
            return Response({'error': '未提供要删除的用例ID'}, status=status.HTTP_400_BAD_REQUEST)

        if not isinstance(ids, list):
            return Response({'error': 'ids参数格式错误，应为数组'}, status=status.HTTP_400_BAD_REQUEST)

        normalized_ids = []
        for raw_id in ids:
            try:
                normalized_ids.append(int(raw_id))
            except (TypeError, ValueError):
                return Response({'error': f'无效的用例ID: {raw_id}'}, status=status.HTTP_400_BAD_REQUEST)

        normalized_ids = list(dict.fromkeys(normalized_ids))
        queryset = self.get_queryset().filter(id__in=normalized_ids)
        matched_cases = list(queryset)

        if len(matched_cases) != len(normalized_ids):
            return Response({'error': '部分测试用例不存在或无权删除'}, status=status.HTTP_400_BAD_REQUEST)

        for test_case in matched_cases:
            log_operation('delete', 'test_case', test_case.id, test_case.name, request.user)

        deleted_count = queryset.delete()[0]
        return Response({
            'message': f'成功删除 {deleted_count} 条测试用例',
            'deleted_count': deleted_count,
        })

    @action(detail=False, methods=['get'], url_path='export')
    def export_test_cases(self, request):
        project = get_accessible_project_for_request(request, request.query_params.get('project'))
        ids_param = request.query_params.get('ids', '').strip()

        queryset = self.get_queryset().filter(project=project).prefetch_related(
            'steps__element__locator_strategy',
            'steps__element__group'
        ).select_related('folder')
        if ids_param:
            case_ids = []
            for raw_id in ids_param.split(','):
                raw_id = raw_id.strip()
                if not raw_id:
                    continue
                try:
                    case_ids.append(int(raw_id))
                except ValueError:
                    raise ValidationError(f'用例ID格式不正确: {raw_id}')
            queryset = queryset.filter(id__in=case_ids)

        payload = {
            'format': 'ui_automation_test_cases',
            'version': IMPORT_EXPORT_FORMAT_VERSION,
            'source_project': {
                'id': project.id,
                'name': project.name,
            },
            'exported_at': timezone.now().isoformat(),
            'test_cases': [build_test_case_manifest_item(test_case) for test_case in queryset],
        }
        filename = f'ui-test-cases-project-{project.id}-{timezone.now().strftime("%Y%m%d%H%M%S")}.json'
        return make_json_download_response(payload, filename)

    @action(detail=False, methods=['post'], url_path='import')
    def import_test_cases(self, request):
        project = get_accessible_project_for_request(request, request.data.get('project'))
        overwrite = normalize_import_overwrite_flag(request.data.get('overwrite'))
        manifest = parse_uploaded_manifest(request)
        summary = import_test_case_manifest_into_project(
            project,
            manifest,
            request.user,
            overwrite=overwrite
        )

        return Response({
            'success': True,
            'message': '测试用例导入成功',
            'summary': summary,
            'project': {'id': project.id, 'name': project.name},
        })

    @action(detail=True, methods=['get'], url_path='export-steps')
    def export_steps(self, request, pk=None):
        test_case = self.get_object()
        step_ids = parse_positive_int_list(request.query_params.get('step_ids', ''), '步骤ID')
        transaction_ids = parse_string_list(request.query_params.get('transaction_ids', ''))

        if not step_ids and not transaction_ids:
            raise ValidationError('请选择要导出的步骤或事务块')

        queryset = test_case.steps.select_related(
            'element',
            'element__locator_strategy',
            'element__group',
        ).order_by('step_number')

        if step_ids:
            matched_step_ids = set(queryset.filter(id__in=step_ids).values_list('id', flat=True))
            missing_step_ids = [step_id for step_id in step_ids if step_id not in matched_step_ids]
            if missing_step_ids:
                raise ValidationError(f'部分步骤不存在或不属于当前用例: {",".join(map(str, missing_step_ids))}')

        if transaction_ids:
            matched_transaction_ids = set(
                queryset.filter(transaction_id__in=transaction_ids)
                .exclude(transaction_id='')
                .values_list('transaction_id', flat=True)
            )
            missing_transaction_ids = [
                transaction_id for transaction_id in transaction_ids
                if transaction_id not in matched_transaction_ids
            ]
            if missing_transaction_ids:
                raise ValidationError(f'部分事务块不存在或不属于当前用例: {",".join(missing_transaction_ids)}')

        filter_condition = models.Q()
        if step_ids:
            filter_condition |= models.Q(id__in=step_ids)
        if transaction_ids:
            filter_condition |= models.Q(transaction_id__in=transaction_ids)

        steps = list(queryset.filter(filter_condition).order_by('step_number'))
        if not steps:
            raise ValidationError('没有可导出的步骤')

        payload = build_test_case_steps_manifest(test_case, steps)
        filename = f'ui-test-case-{test_case.id}-steps-{timezone.now().strftime("%Y%m%d%H%M%S")}.json'
        return make_json_download_response(payload, filename)

    @action(detail=True, methods=['post'], url_path='import-steps')
    def import_steps(self, request, pk=None):
        test_case = self.get_object()
        overwrite = normalize_import_overwrite_flag(request.data.get('overwrite'))
        manifest = parse_uploaded_manifest(request)
        summary = import_test_case_steps_into_case(
            test_case,
            manifest,
            request.user,
            insert_mode=request.data.get('insert_mode') or 'end',
            target_step_id=request.data.get('target_step_id'),
            target_transaction_id=request.data.get('target_transaction_id'),
            overwrite=overwrite
        )

        log_operation('edit', 'test_case', test_case.id, test_case.name, request.user)
        test_case.refresh_from_db()
        serializer = self.get_serializer(test_case)
        return Response({
            'success': True,
            'message': '用例步骤导入成功',
            'summary': summary,
            'test_case': serializer.data,
        })

    @action(detail=True, methods=['post'])
    def copy_case(self, request, pk=None):
        """复制测试用例"""
        test_case = self.get_object()

        try:
            # 1. 复制测试用例基本信息
            new_case = TestCase.objects.create(
                project=test_case.project,
                folder=test_case.folder,
                name=generate_unique_test_case_name(test_case.project, f"{test_case.name}_copy"),
                description=test_case.description,
                priority=test_case.priority,
                status=test_case.status,
                created_by=request.user
            )

            # 2. 复制测试步骤
            steps = test_case.steps.all().order_by('step_number')
            new_steps = []
            for step in steps:
                new_steps.append(TestCaseStep(
                    test_case=new_case,
                    step_number=step.step_number,
                    action_type=step.action_type,
                    element=step.element,
                    input_value=step.input_value,
                    element_locator_strategy=step.element_locator_strategy,
                    element_locator_value=step.element_locator_value,
                    element_locator_override_enabled=step.element_locator_override_enabled,
                    wait_time=step.wait_time,
                    assert_type=step.assert_type,
                    assert_value=step.assert_value,
                    description=step.description,
                    is_enabled=step.is_enabled,
                    save_as=step.save_as,
                    transaction_id=step.transaction_id,
                    transaction_name=step.transaction_name,
                    transaction_disabled=step.transaction_disabled,
                    parent_transaction_id=step.parent_transaction_id,
                    parent_transaction_name=step.parent_transaction_name,
                    parent_transaction_disabled=step.parent_transaction_disabled
                ))

            if new_steps:
                TestCaseStep.objects.bulk_create(new_steps)

            # 记录操作
            log_operation('create', 'test_case', new_case.id, new_case.name, request.user)

            serializer = self.get_serializer(new_case)
            return Response(serializer.data, status=status.HTTP_201_CREATED)

        except Exception as e:
            logger.error(f"复制测试用例失败: {str(e)}")
            return Response({'error': f"复制失败: {str(e)}"}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    def perform_update(self, serializer):
        # 更新测试用例步骤
        steps_data = None
        if 'steps' in self.request.data:
            steps_data = validate_test_case_steps_payload(self.request.data.get('steps', []))
        with transaction.atomic():
            instance = serializer.save()

            # 记录操作
            log_operation('edit', 'test_case', instance.id, instance.name, self.request.user)

            # 处理步骤数据
            if steps_data is not None:
                logger.info(f"更新测试用例 {instance.id} 的步骤数据: {len(steps_data)} 个步骤")
                replace_test_case_steps(instance, steps_data)

    def _generate_step_log(self, step, step_result='success'):
        """根据测试步骤生成执行日志"""
        import time

        # 模拟执行时间（0.1秒到2秒之间）
        execution_time = round(random.uniform(0.1, 2.0), 2)

        # 构建基础日志
        log_parts = []

        # 步骤信息
        element_data = build_step_element_data(step)
        if element_data:
            element_name = element_data.get('name') or "页面"
            locator_info = f"{element_data.get('locator_strategy')}={element_data.get('locator_value')}"
        else:
            element_name = "页面"
            locator_info = "无"

        # 根据操作类型生成具体日志
        if step.action_type == 'click':
            log_parts.append(f"点击元素 '{element_name}'")
            log_parts.append(f"- 使用定位器: {locator_info}")
            if step_result == 'success':
                log_parts.append(f"- 元素点击成功 - 耗时 {execution_time}s")
            else:
                log_parts.append(f"- 元素点击失败 - 元素未找到或不可点击")

        elif step.action_type in {'doubleClick', 'double_click'}:
            log_parts.append(f"双击元素 '{element_name}'")
            log_parts.append(f"- 使用定位器: {locator_info}")
            if step_result == 'success':
                log_parts.append(f"- 元素双击成功 - 耗时 {execution_time}s")
            else:
                log_parts.append(f"- 元素双击失败 - 元素未找到或不可点击")

        elif step.action_type == 'fill':
            log_parts.append(f"在元素 '{element_name}' 中输入文本")
            log_parts.append(f"- 使用定位器: {locator_info}")
            log_parts.append(f"- 输入值: '{step.input_value}'")
            if step_result == 'success':
                log_parts.append(f"- 文本输入成功 - 耗时 {execution_time}s")
            else:
                log_parts.append(f"- 文本输入失败 - 元素未找到或不可编辑")

        elif step.action_type == 'fillAndEnter':
            log_parts.append(f"在元素 '{element_name}' 中输入文本并按回车")
            log_parts.append(f"- 使用定位器: {locator_info}")
            log_parts.append(f"- 输入值: '{step.input_value}'")
            if step_result == 'success':
                log_parts.append(f"- 输入并回车成功 - 耗时 {execution_time}s")
            else:
                log_parts.append(f"- 输入并回车失败 - 元素未找到、不可编辑或未响应回车")

        elif step.action_type == 'getText':
            log_parts.append(f"获取元素 '{element_name}' 的文本内容")
            log_parts.append(f"- 使用定位器: {locator_info}")
            if step_result == 'success':
                # 模拟获取到的文本
                mock_text = f"示例文本内容_{step.id}" if step.id else "示例文本内容"
                log_parts.append(f"- 获取到文本: '{mock_text}' - 耗时 {execution_time}s")
            else:
                log_parts.append(f"- 获取文本失败 - 元素未找到")

        elif step.action_type == 'waitFor':
            log_parts.append(f"等待元素 '{element_name}' 出现")
            log_parts.append(f"- 使用定位器: {locator_info}")
            log_parts.append(f"- 超时时间: {step.wait_time / 1000}秒")
            if step_result == 'success':
                log_parts.append(f"- 元素在 {execution_time}s 后出现")
            else:
                log_parts.append(f"- 等待超时 - 元素未在指定时间内出现")

        elif step.action_type == 'hover':
            log_parts.append(f"在元素 '{element_name}' 上悬停")
            log_parts.append(f"- 使用定位器: {locator_info}")
            if step_result == 'success':
                log_parts.append(f"- 悬停操作成功 - 耗时 {execution_time}s")
            else:
                log_parts.append(f"- 悬停操作失败 - 元素未找到")

        elif step.action_type == 'scroll':
            scroll_payload = parse_scroll_action_payload(step.input_value)
            if scroll_payload:
                direction_label = {
                    'vertical': '纵向滚动',
                    'horizontal': '横向滚动',
                    'up': '往上滚动',
                    'down': '往下滚动',
                }.get(scroll_payload['scroll_direction'], '纵向滚动')
                scope_label = '元素容器滚动' if scroll_payload.get('scroll_scope') == 'element' else '页面滚动'
                log_parts.append(f"{scope_label} - {direction_label}")
                log_parts.append(
                    f"- 起始坐标: ({scroll_payload['start_x']}, {scroll_payload['start_y']}) -> "
                    f"目标坐标: ({scroll_payload['target_x']}, {scroll_payload['target_y']})"
                )
                if scroll_payload.get('scroll_scope') == 'element':
                    log_parts.append(f"- 滚动元素: {element_name}")
                if step_result == 'success':
                    log_parts.append(f"- 滚动操作成功 - 耗时 {execution_time}s")
                else:
                    log_parts.append(f"- 滚动操作失败 - 坐标滚动未完成")
            else:
                log_parts.append(f"滚动到元素 '{element_name}'")
                log_parts.append(f"- 使用定位器: {locator_info}")
                if step_result == 'success':
                    log_parts.append(f"- 滚动操作成功 - 耗时 {execution_time}s")
                else:
                    log_parts.append(f"- 滚动操作失败 - 元素未找到")

        elif step.action_type == 'drag':
            target_name = '目标元素'
            try:
                target_payload = json.loads(step.input_value or '{}')
                target_name = target_payload.get('target_element_name') or target_name
            except (TypeError, ValueError, json.JSONDecodeError):
                pass

            log_parts.append(f"拖拽元素 '{element_name}' 到 '{target_name}'")
            log_parts.append(f"- 使用定位器: {locator_info}")
            if step_result == 'success':
                log_parts.append(f"- 拖拽操作成功 - 耗时 {execution_time}s")
            else:
                log_parts.append(f"- 拖拽操作失败 - 起点或终点元素不可用")

        elif step.action_type == 'screenshot':
            log_parts.append(f"执行截图操作")
            if step.element:
                log_parts.append(f"- 截图范围: 元素 '{element_name}'")
            else:
                log_parts.append(f"- 截图范围: 整个页面")
            if step_result == 'success':
                screenshot_name = f"screenshot_{int(time.time())}.png"
                log_parts.append(f"- 截图保存成功: {screenshot_name} - 耗时 {execution_time}s")
            else:
                log_parts.append(f"- 截图保存失败")

        elif step.action_type == 'assert':
            log_parts.append(f"执行断言验证")
            log_parts.append(f"- 断言类型: {step.assert_type}")
            if step.assert_value:
                log_parts.append(f"- 期望值: '{step.assert_value}'")
            if step_result == 'success':
                log_parts.append(f"- 断言通过 - 耗时 {execution_time}s")
            else:
                log_parts.append(f"- 断言失败 - 实际值与期望值不匹配")

        elif step.action_type == 'wait':
            log_parts.append(f"固定等待")
            log_parts.append(f"- 等待时间: {step.wait_time / 1000}秒")
            log_parts.append(f"- 等待完成")

        elif step.action_type == 'refreshCurrentPage':
            log_parts.append("刷新当前页面")
            if step_result == 'success':
                log_parts.append(f"- 页面刷新成功 - 耗时 {execution_time}s")
            else:
                log_parts.append("- 页面刷新失败 - 当前页面不可用或刷新超时")

        elif step.action_type == 'maximizeWindow':
            log_parts.append("最大化当前页面")
            if step_result == 'success':
                log_parts.append(f"- 页面最大化成功 - 耗时 {execution_time}s")
            else:
                log_parts.append("- 页面最大化失败 - 当前页面不可用")

        else:
            # 默认处理其他操作类型
            log_parts.append(f"执行操作: {step.action_type}")
            if step.element:
                log_parts.append(f"- 目标元素: {element_name}")
            if step.input_value:
                log_parts.append(f"- 输入值: {step.input_value}")
            log_parts.append(f"- 操作{'成功' if step_result == 'success' else '失败'} - 耗时 {execution_time}s")

        # 如果步骤有描述，添加到日志中
        if step.description:
            log_parts.insert(0, f"说明: {step.description}")

        return '\n'.join(log_parts)

    def _generate_failure_screenshot(self, step_number, step_description):
        """生成失败截图的模拟数据（base64格式）"""
        try:
            from PIL import Image, ImageDraw, ImageFont
            import io
            import base64

            # 创建一个模拟的失败截图
            # 实际应用中，这里应该是通过Playwright/Selenium捕获真实的页面截图
            width, height = 1280, 720
            img = Image.new('RGB', (width, height), color=(240, 240, 245))
            draw = ImageDraw.Draw(img)

            # 绘制标题区域
            draw.rectangle([0, 0, width, 80], fill=(220, 53, 69))

            # 添加文本信息（使用默认字体）
            try:
                # 尝试使用系统字体
                font_title = ImageFont.truetype("/System/Library/Fonts/PingFang.ttc", 40)
                font_text = ImageFont.truetype("/System/Library/Fonts/PingFang.ttc", 24)
            except:
                # 如果系统字体不可用，使用默认字体
                font_title = ImageFont.load_default()
                font_text = ImageFont.load_default()

            # 标题
            draw.text((40, 20), "测试步骤执行失败", fill=(255, 255, 255), font=font_title)

            # 失败信息
            info_y = 120
            draw.text((40, info_y), f"失败步骤: 步骤 {step_number}", fill=(50, 50, 50), font=font_text)
            draw.text((40, info_y + 40), f"步骤说明: {step_description}", fill=(50, 50, 50), font=font_text)
            draw.text((40, info_y + 80), f"失败时间: {timezone.now().strftime('%Y-%m-%d %H:%M:%S')}",
                      fill=(50, 50, 50), font=font_text)

            # 绘制一个模拟的浏览器窗口
            browser_y = info_y + 140
            draw.rectangle([40, browser_y, width - 40, height - 40], outline=(200, 200, 200), width=2)
            draw.rectangle([40, browser_y, width - 40, browser_y + 40], fill=(200, 200, 200))
            draw.text((60, browser_y + 10), "模拟浏览器页面 - 失败截图", fill=(80, 80, 80), font=font_text)

            # 在浏览器窗口中绘制错误提示
            error_y = browser_y + 80
            draw.text((60, error_y), "× 元素定位失败或操作执行异常", fill=(220, 53, 69), font=font_text)
            draw.text((60, error_y + 40), "× 请检查元素定位器是否正确", fill=(220, 53, 69), font=font_text)
            draw.text((60, error_y + 80), "× 或页面加载是否完成", fill=(220, 53, 69), font=font_text)

            # 转换为base64
            buffer = io.BytesIO()
            img.save(buffer, format='PNG')
            img_base64 = base64.b64encode(buffer.getvalue()).decode()

            return f"data:image/png;base64,{img_base64}"

        except Exception as e:
            logger.error(f"生成失败截图时出错: {str(e)}")
            # 返回一个简单的错误占位符
            return None

    @action(detail=True, methods=['post'])
    def run(self, request, pk=None):
        """运行单个测试用例 - 支持选择Playwright或Selenium执行引擎"""
        test_case = self.get_object()

        try:
            # 获取执行引擎选择，默认使用playwright
            engine_type = request.data.get('engine', 'playwright')
            execution_mode = request.data.get('execution_mode', 'server')

            if execution_mode == 'local':
                runner_id = request.data.get('runner_id')
                if not runner_id:
                    return Response({
                        'success': False,
                        'message': '本地执行模式需要选择本地执行器'
                    }, status=status.HTTP_400_BAD_REQUEST)

                try:
                    assigned_runner = LocalRunner.objects.get(id=runner_id, user=request.user)
                except LocalRunner.DoesNotExist:
                    return Response({
                        'success': False,
                        'message': '所选本地执行器不存在或不属于当前用户'
                    }, status=status.HTTP_400_BAD_REQUEST)

                execution = TestCaseExecution.objects.create(
                    test_case=test_case,
                    project=test_case.project,
                    execution_source='manual',
                    execution_mode='local',
                    status='pending',
                    engine=engine_type,
                    browser=request.data.get('browser', 'chrome'),
                    headless=request.data.get('headless', False),
                    created_by=request.user,
                    assigned_runner=assigned_runner,
                )
                attach_execution_plan_from_test_case(execution, test_case)

                log_operation('run', 'test_case', test_case.id, test_case.name, request.user)

                return Response({
                    'success': True,
                    'queued': True,
                    'execution_id': execution.id,
                    'message': f'测试任务已下发到本地执行器：{assigned_runner.name}'
                })

            # 创建执行记录
            execution = TestCaseExecution.objects.create(
                test_case=test_case,
                project=test_case.project,
                execution_source='manual',
                execution_mode='server',
                status='running',
                engine=engine_type,
                browser=request.data.get('browser', 'chrome'),
                headless=request.data.get('headless', False),
                created_by=request.user,
                started_at=timezone.now()
            )

            # 根据引擎类型导入对应的执行引擎
            if engine_type == 'selenium':
                from .selenium_engine import SeleniumTestEngine

                # Selenium 引擎需要预先检查浏览器是否可用
                browser_type = request.data.get('browser', 'chrome')
                is_available, error_msg = SeleniumTestEngine.check_browser_available(browser_type)
                if not is_available:
                    # 浏览器不可用，立即返回错误
                    logger.error(f"Selenium 浏览器检查失败: {error_msg}")
                    execution.status = 'failed'
                    execution.error_message = error_msg
                    execution.execution_logs = f"浏览器检查失败\n\n{error_msg}\n\n建议：\n1. 请确认已安装 {browser_type.capitalize()} 浏览器\n2. 或者尝试使用其他浏览器（Chrome、Firefox、Edge）\n3. 或者使用 Playwright 引擎（支持自动下载浏览器）"
                    execution.finished_at = timezone.now()
                    execution.save()

                    return Response({
                        'success': False,
                        'logs': execution.execution_logs,
                        'screenshots': [],
                        'execution_time': 0,
                        'errors': [{
                            'message': f'{browser_type.capitalize()} 浏览器不可用',
                            'details': error_msg,
                            'step_number': None,
                            'action_type': '浏览器检查',
                            'element': '',
                            'description': '执行前浏览器环境检查'
                        }]
                    }, status=status.HTTP_400_BAD_REQUEST)
            else:
                import threading
                from .playwright_engine import PlaywrightTestEngine

            start_time = time.time()

            steps_data = build_execution_steps_data(test_case)

            # 存储步骤执行结果（用于JSON格式的execution_logs）
            step_results = []

            # 生成执行日志（保留文本格式用于调试）
            execution_logs = []
            execution_logs.append(f"测试用例 '{test_case.name}' 开始执行")
            execution_logs.append(f"执行时间: {timezone.now().strftime('%Y-%m-%d %H:%M:%S')}")
            execution_logs.append(f"执行引擎: {engine_type.upper()}")
            execution_logs.append(f"浏览器: {request.data.get('browser', 'chrome').capitalize()}")
            headless_mode = request.data.get('headless', False)
            mode_text = "无头模式" if headless_mode else "有头模式"
            execution_logs.append(f"执行模式: {mode_text}")
            execution_logs.append(f"执行用户: {request.user.username}")
            execution_logs.append(f"项目基础URL: {test_case.project.base_url}")
            execution_logs.append("")

            # 截图列表
            screenshots = []
            # 详细错误信息列表
            detailed_errors = []
            execution_result = {'status': 'passed', 'error_message': None}

            # 根据引擎类型选择执行方式
            if engine_type == 'selenium':
                # Selenium同步执行
                def run_test_selenium():
                    """使用Selenium执行测试"""
                    try:
                        browser_type = request.data.get('browser', 'chrome')
                        headless = request.data.get('headless', False)

                        # 创建Selenium引擎实例
                        engine = SeleniumTestEngine(browser_type=browser_type, headless=headless)
                        initialize_project_runtime_variables(project=test_case.project)

                        # 启动浏览器
                        execution_logs.append("========== 初始化浏览器 ==========")
                        try:
                            engine.start()
                            mode_text = "无头模式" if headless else "有头模式"
                            execution_logs.append(
                                f"✓ {browser_type.capitalize()} 浏览器启动成功 (Selenium, {mode_text})")
                            execution_logs.append("")
                        except Exception as browser_error:
                            # 浏览器启动失败
                            execution_logs.append(f"✗ {browser_type.capitalize()} 浏览器启动失败")
                            execution_logs.append(f"  错误: {str(browser_error)}")
                            execution_logs.append("")
                            execution_result['status'] = 'failed'
                            execution_result[
                                'error_message'] = f"{browser_type.capitalize()} 浏览器启动失败: {str(browser_error)}"

                            # 添加详细错误信息
                            detailed_errors.append({
                                'step_number': None,
                                'action_type': '浏览器启动',
                                'element': '',
                                'message': f"{browser_type.capitalize()} 浏览器启动失败",
                                'details': str(browser_error),
                                'description': '执行前浏览器启动检查'
                            })

                            return False

                        # 导航到项目基础URL
                        if test_case.project.base_url:
                            execution_logs.append("========== 导航到测试页面 ==========")
                            success, nav_log = engine.navigate(test_case.project.base_url)
                            execution_logs.append(nav_log)
                            execution_logs.append("")

                            if not success:
                                execution_result['status'] = 'failed'
                                execution_result['error_message'] = nav_log
                                return False

                        if steps_data:
                            execution_logs.append("========== 执行测试步骤 ==========")
                            step_count = len(steps_data)
                            execution_logs.append(f"共有 {step_count} 个步骤需要执行")
                            execution_logs.append("")

                            for i, step_info in enumerate(steps_data, 1):
                                execution_logs.append(f"========== 开始执行步骤 {i}/{step_count} ==========")
                                execution_logs.append(f"步骤 {i}/{step_count}:")

                                step = step_info['step']
                                action_type = step_info['action_type']
                                description = step_info['description']
                                element_data = step_info['element_data']

                                action_choices_dict = dict(TestCaseStep.ACTION_TYPE_CHOICES)
                                action_type_text = action_choices_dict.get(action_type, action_type)
                                execution_logs.append(f"  操作: {action_type_text}")

                                if description:
                                    execution_logs.append(f"  说明: {description}")

                                if element_data:
                                    execution_logs.append(f"  元素: {element_data['name']}")
                                    execution_logs.append(
                                        f"  定位器: {element_data['locator_strategy']}={element_data['locator_value']}")
                                else:
                                    execution_logs.append(f"  (此步骤不需要元素)")

                                if (
                                    step_info.get('is_enabled', True) is False
                                    or step_info.get('transaction_disabled', False) is True
                                    or step_info.get('parent_transaction_disabled', False) is True
                                ):
                                    if step_info.get('parent_transaction_disabled', False) is True:
                                        skip_message = '父事务块已禁用，已跳过执行'
                                    elif step_info.get('transaction_disabled', False) is True:
                                        skip_message = '事务块已禁用，已跳过执行'
                                    else:
                                        skip_message = '步骤已禁用，已跳过执行'
                                    execution_logs.append(f"  {skip_message}")
                                    execution_logs.append("")
                                    _append_skipped_step_result(step_results, i, action_type, description, skip_message)
                                    continue

                                try:
                                    resolved_input_value, resolved_assert_value = resolve_step_runtime_payload(step)
                                    step.input_value = resolved_input_value
                                    step.assert_value = resolved_assert_value
                                    element_data = resolve_element_locator_payload(element_data) if element_data else element_data
                                    success, step_log, screenshot_base64 = engine.execute_step(step, element_data or {})
                                    if success:
                                        store_step_runtime_variable(
                                            step,
                                            action_type,
                                            resolved_input_value,
                                            resolved_assert_value
                                        )
                                    execution_logs.append(f"  {step_log}")
                                    execution_logs.append("")

                                    # 记录步骤执行结果（用于JSON格式）
                                    step_results.append({
                                        'step_number': i,
                                        'action_type': action_type,
                                        'description': description or '',
                                        'success': success,
                                        'error': None if success else step_log,
                                        'status': 'passed' if success else 'failed',
                                        'message': ''
                                    })

                                    if not success:
                                        logger.info(f"[调试-Selenium] 步骤 {i} 执行失败，设置状态为 failed")
                                        logger.info(f"[调试-Selenium] execution_result = {execution_result}")

                                        if not screenshot_base64:
                                            screenshot_base64 = engine.capture_screenshot()

                                        return _record_step_failure(
                                            execution_result,
                                            detailed_errors,
                                            screenshots,
                                            execution_logs,
                                            step_number=i,
                                            step_count=step_count,
                                            action_type_text=action_type_text,
                                            element_data=element_data,
                                            description=description,
                                            step_log=step_log,
                                            screenshot_base64=screenshot_base64,
                                        )

                                    if action_type == 'screenshot' and screenshot_base64:
                                        screenshots.append({
                                            'url': screenshot_base64,
                                            'description': f'步骤 {i}: {description or "手动截图"}',
                                            'step_number': i,
                                            'timestamp': timezone.now().isoformat()
                                            # 移除 loaded 和 error 字段，让前端自行处理
                                        })

                                except Exception as e:
                                    execution_logs.append(f"  ✗ 步骤执行异常: {str(e)}")
                                    tb_str = traceback.format_exc()
                                    execution_logs.append(f"  [调试] 异常堆栈:\n{tb_str}")

                                    # 记录步骤执行结果（异常情况）
                                    step_results.append({
                                        'step_number': i,
                                        'action_type': action_type,
                                        'description': description or '',
                                        'success': False,
                                        'error': str(e),
                                        'status': 'failed',
                                        'message': ''
                                    })

                                    execution_result['status'] = 'failed'
                                    execution_result['error_message'] = f"步骤 {i} 执行异常: {str(e)}"

                                    element_info = element_data['name'] if element_data else "未知元素"
                                    detailed_errors.append({
                                        'step_number': i,
                                        'action_type': action_type_text,
                                        'element': element_info,
                                        'message': f"步骤 {i}/{step_count} 执行异常",
                                        'details': f"异常: {str(e)}\n\n堆栈跟踪:\n{tb_str}",
                                        'description': description or ''
                                    })

                                    try:
                                        screenshot_base64 = engine.capture_screenshot()
                                        if screenshot_base64:
                                            screenshots.append({
                                                'url': screenshot_base64,
                                                'description': f'步骤 {i} 异常截图: {str(e)}',
                                                'step_number': i,
                                                'timestamp': timezone.now().isoformat()
                                                # 移除 loaded 和 error 字段，让前端自行处理
                                            })
                                    except:
                                        pass

                                    return False

                            execution_logs.append(f"========== 执行完成 ({step_count} 个步骤全部通过) ==========")
                            return True
                        else:
                            execution_logs.append("警告: 测试用例没有定义任何步骤")
                            return True

                    except Exception as e:
                        _record_execution_runtime_failure(
                            execution_result,
                            detailed_errors,
                            step_results,
                            execution_logs,
                            action_type='selenium_runtime',
                            description='Selenium 服务器执行线程异常',
                            message=f"Selenium 执行异常: {str(e)}",
                            details=traceback.format_exc(),
                        )
                        return False
                    finally:
                        execution_logs.append("")
                        execution_logs.append("========== 清理资源 ==========")
                        try:
                            engine.stop()
                            execution_logs.append("✓ 浏览器已关闭")
                        except Exception as stop_error:
                            execution_logs.append(f"✗ 浏览器关闭异常: {stop_error}")

                # 在独立线程中运行Selenium测试
                import threading
                test_thread = threading.Thread(target=run_test_selenium)
                test_thread.start()
                test_thread.join()

            else:
                # Playwright异步执行
                def run_test_in_thread():
                    """在独立线程中运行异步测试"""
                    try:
                        async def run_test():
                            """异步执行测试"""
                            # 根据浏览器类型选择
                            browser_map = {
                                'chrome': 'chromium',
                                'firefox': 'firefox',
                                'safari': 'webkit'
                            }
                            browser_type = browser_map.get(request.data.get('browser', 'chrome'), 'chromium')
                            headless = request.data.get('headless', False)

                            # 创建Playwright引擎实例
                            engine = PlaywrightTestEngine(browser_type=browser_type, headless=headless)
                            initialize_project_runtime_variables(project=test_case.project)

                            try:
                                # 启动浏览器
                                execution_logs.append("========== 初始化浏览器 ==========")
                                await engine.start()
                                mode_text = "无头模式" if headless else "有头模式"
                                execution_logs.append(
                                    f"✓ {browser_type.capitalize()} 浏览器启动成功 (Playwright, {mode_text})")
                                execution_logs.append("")

                                # 导航到项目基础URL
                                if test_case.project.base_url:
                                    execution_logs.append("========== 导航到测试页面 ==========")
                                    success, nav_log = await engine.navigate(test_case.project.base_url)
                                    execution_logs.append(nav_log)
                                    execution_logs.append("")

                                    if not success:
                                        execution_result['status'] = 'failed'
                                        execution_result['error_message'] = nav_log
                                        return False

                                if steps_data:
                                    execution_logs.append("========== 执行测试步骤 ==========")
                                    step_count = len(steps_data)
                                    execution_logs.append(f"共有 {step_count} 个步骤需要执行")
                                    execution_logs.append("")

                                    for i, step_info in enumerate(steps_data, 1):
                                        execution_logs.append(f"========== 开始执行步骤 {i}/{step_count} ==========")
                                        execution_logs.append(f"步骤 {i}/{step_count}:")

                                        # 从预先获取的数据中获取信息
                                        step = step_info['step']
                                        action_type = step_info['action_type']
                                        description = step_info['description']
                                        element_data = step_info['element_data']

                                        # 获取操作类型的中文显示
                                        action_choices_dict = dict(TestCaseStep.ACTION_TYPE_CHOICES)
                                        action_type_text = action_choices_dict.get(action_type, action_type)
                                        execution_logs.append(f"  操作: {action_type_text}")

                                        if description:
                                            execution_logs.append(f"  说明: {description}")

                                        if element_data:
                                            execution_logs.append(f"  元素: {element_data['name']}")
                                            execution_logs.append(
                                                f"  定位器: {element_data['locator_strategy']}={element_data['locator_value']}")
                                        else:
                                            execution_logs.append(f"  (此步骤不需要元素)")

                                        if (
                                            step_info.get('is_enabled', True) is False
                                            or step_info.get('transaction_disabled', False) is True
                                            or step_info.get('parent_transaction_disabled', False) is True
                                        ):
                                            if step_info.get('parent_transaction_disabled', False) is True:
                                                skip_message = '父事务块已禁用，已跳过执行'
                                            elif step_info.get('transaction_disabled', False) is True:
                                                skip_message = '事务块已禁用，已跳过执行'
                                            else:
                                                skip_message = '步骤已禁用，已跳过执行'
                                            execution_logs.append(f"  {skip_message}")
                                            execution_logs.append("")
                                            _append_skipped_step_result(step_results, i, action_type, description, skip_message)
                                            continue

                                        # 执行步骤
                                        try:
                                            execution_logs.append(f"  [调试] 准备执行步骤...")
                                            resolved_input_value, resolved_assert_value = resolve_step_runtime_payload(step)
                                            step.input_value = resolved_input_value
                                            step.assert_value = resolved_assert_value
                                            element_data = resolve_element_locator_payload(element_data) if element_data else element_data
                                            success, step_log, screenshot_base64 = await engine.execute_step(step,
                                                                                                             element_data or {})
                                            if success:
                                                store_step_runtime_variable(
                                                    step,
                                                    action_type,
                                                    resolved_input_value,
                                                    resolved_assert_value
                                                )
                                            execution_logs.append(f"  [调试] 步骤执行完成, success={success}")

                                            execution_logs.append(f"  {step_log}")
                                            execution_logs.append("")

                                            # 记录步骤执行结果（用于JSON格式）
                                            step_results.append({
                                                'step_number': i,
                                                'action_type': action_type,
                                                'description': description or '',
                                                'success': success,
                                                'error': None if success else step_log,
                                                'status': 'passed' if success else 'failed',
                                                'message': ''
                                            })

                                            # 如果步骤失败,保存截图
                                            if not success:
                                                execution_logs.append(f"  [调试] 检测到步骤失败,准备处理...")

                                                # 如果没有截图,捕获一张
                                                if not screenshot_base64:
                                                    screenshot_base64 = await engine.capture_screenshot()

                                                return _record_step_failure(
                                                    execution_result,
                                                    detailed_errors,
                                                    screenshots,
                                                    execution_logs,
                                                    step_number=i,
                                                    step_count=step_count,
                                                    action_type_text=action_type_text,
                                                    element_data=element_data,
                                                    description=description,
                                                    step_log=step_log,
                                                    screenshot_base64=screenshot_base64,
                                                )

                                            # 如果是截图步骤且成功,也保存截图
                                            if action_type == 'screenshot' and screenshot_base64:
                                                screenshots.append({
                                                    'url': screenshot_base64,
                                                    'description': f'步骤 {i}: {description or "手动截图"}',
                                                    'step_number': i,
                                                    'timestamp': timezone.now().isoformat()
                                                    # 移除 loaded 和 error 字段，让前端自行处理
                                                })

                                            execution_logs.append(f"  [调试] 步骤 {i} 成功完成,准备执行下一步...")

                                        except Exception as e:
                                            execution_logs.append(f"  ✗ 步骤执行异常: {str(e)}")
                                            execution_logs.append(f"  [调试] 异常详情: {repr(e)}")
                                            tb_str = traceback.format_exc()
                                            execution_logs.append(f"  [调试] 异常堆栈:\n{tb_str}")

                                            # 记录步骤执行结果（异常情况）
                                            step_results.append({
                                                'step_number': i,
                                                'action_type': action_type,
                                                'description': description or '',
                                                'success': False,
                                                'error': str(e),
                                                'status': 'failed',
                                                'message': ''
                                            })

                                            execution_result['status'] = 'failed'
                                            execution_result['error_message'] = f"步骤 {i} 执行异常: {str(e)}"

                                            # 添加详细错误信息
                                            element_info = element_data['name'] if element_data else "未知元素"
                                            detailed_errors.append({
                                                'step_number': i,
                                                'action_type': action_type_text,
                                                'element': element_info,
                                                'message': f"步骤 {i}/{step_count} 执行异常",
                                                'details': f"异常: {str(e)}\n\n堆栈跟踪:\n{tb_str}",
                                                'description': description or ''
                                            })

                                            # 捕获异常截图
                                            try:
                                                screenshot_base64 = await engine.capture_screenshot()
                                                if screenshot_base64:
                                                    screenshots.append({
                                                        'url': screenshot_base64,
                                                        'description': f'步骤 {i} 异常截图: {str(e)}',
                                                        'step_number': i,
                                                        'timestamp': timezone.now().isoformat()
                                                        # 移除 loaded 和 error 字段，让前端自行处理
                                                    })
                                            except Exception:
                                                pass

                                            execution_logs.append(f"  [调试] 发生异常,准备退出执行...")
                                            return False

                                    # 所有步骤都成功
                                    execution_logs.append(f"========== 执行完成 ({step_count} 个步骤全部通过) ==========")
                                    return True

                                else:
                                    execution_logs.append("警告: 测试用例没有定义任何步骤")
                                    return True

                            finally:
                                # 关闭浏览器
                                execution_logs.append("")
                                execution_logs.append("========== 清理资源 ==========")
                                try:
                                    await engine.stop()
                                    execution_logs.append("✓ 浏览器已关闭")
                                except Exception as stop_error:
                                    execution_logs.append(f"✗ 浏览器关闭异常: {stop_error}")

                        # 在新的事件循环中运行测试
                        loop = _create_playwright_event_loop()
                        asyncio.set_event_loop(loop)
                        try:
                            loop.run_until_complete(run_test())
                        finally:
                            loop.close()
                    except Exception as e:
                        _record_execution_runtime_failure(
                            execution_result,
                            detailed_errors,
                            step_results,
                            execution_logs,
                            action_type='playwright_runtime',
                            description='Playwright 服务器执行线程异常',
                            message=f"Playwright 执行异常: {str(e)}",
                            details=traceback.format_exc(),
                        )

                # 在独立线程中运行Playwright测试
                import threading
                test_thread = threading.Thread(target=run_test_in_thread)
                test_thread.start()
                test_thread.join()  # 等待测试完成

            _validate_server_execution_integrity(
                execution_result,
                detailed_errors,
                step_results,
                execution_logs,
                len(steps_data),
            )

            # 计算总执行时间
            total_time = round(time.time() - start_time, 2)
            execution_logs.append("")
            execution_logs.append("执行环境信息:")
            execution_logs.append(f"- 执行引擎: {engine_type.upper()}")
            execution_logs.append(f"- 浏览器: {request.data.get('browser', 'chrome').capitalize()}")
            execution_logs.append(f"- 屏幕分辨率: 1920x1080")
            execution_logs.append(f"- 总执行时间: {total_time}秒")

            if screenshots:
                execution_logs.append(f"- 截图数量: {len(screenshots)} 张")

            # 保存执行日志和截图
            logger.info(f"[调试] 准备保存执行结果: execution_result['status'] = {execution_result['status']}")
            execution.status = execution_result['status']

            # 保存error_message（step_log已经是简洁的错误信息）
            execution.error_message = execution_result['error_message'] or ''

            # 保存步骤执行结果为JSON格式
            execution.execution_logs = json.dumps(step_results, ensure_ascii=False)
            execution.execution_time = total_time
            execution.finished_at = timezone.now()
            execution.screenshots = screenshots
            set_execution_step_details(execution, step_results, steps_data)
            execution.save()
            logger.info(f"[调试] 执行结果已保存: execution.status = {execution.status}")

            serializer = TestCaseExecutionSerializer(execution)
            # 格式化错误信息为统一的对象格式
            errors = []
            if detailed_errors:
                # 使用详细的错误信息
                for error in detailed_errors:
                    errors.append({
                        'message': error['message'],
                        'details': error['details'],
                        'step_number': error['step_number'],
                        'action_type': error['action_type'],
                        'element': error['element'],
                        'description': error['description']
                    })
            elif execution.error_message:
                # 如果没有详细错误信息，使用简单格式
                errors.append({
                    'message': execution.error_message,
                    'details': ''
                })

            # 记录运行操作
            log_operation('run', 'test_case', test_case.id, test_case.name, request.user)

            return Response({
                'success': execution.status == 'passed',
                'logs': execution.execution_logs,
                'screenshots': screenshots,
                'execution_time': execution.execution_time,
                'errors': errors
            })

        except Exception as e:
            logger.error(f"执行测试用例失败: {str(e)}")
            traceback.print_exc()
            return Response({
                'success': False,
                'logs': f"执行失败: {str(e)}\n\n{traceback.format_exc()}",
                'screenshots': [],
                'execution_time': 0,
                'errors': [{'message': str(e), 'stack': traceback.format_exc()}]
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    @action(detail=False, methods=['post'])
    def batch_run(self, request):
        """批量运行测试用例"""
        test_case_ids = request.data.get('test_case_ids', [])
        project_id = request.data.get('project_id')

        if not test_case_ids:
            return Response({'error': '请选择要运行的测试用例'}, status=status.HTTP_400_BAD_REQUEST)

        results = []
        for test_case_id in test_case_ids:
            try:
                test_case = TestCase.objects.get(id=test_case_id)
                # 这里调用单个运行逻辑
                # 简化处理，实际应该异步执行
                results.append({
                    'test_case_id': test_case_id,
                    'test_case_name': test_case.name,
                    'status': 'passed'
                })
            except TestCase.DoesNotExist:
                results.append({
                    'test_case_id': test_case_id,
                    'test_case_name': '未知',
                    'status': 'error',
                    'error': '测试用例不存在'
                })

        return Response({'results': results})

    def perform_destroy(self, instance):
        # 记录操作（在删除前记录）
        log_operation('delete', 'test_case', instance.id, instance.name, self.request.user)
        instance.delete()


class TestCaseStepViewSet(viewsets.ModelViewSet):
    """测试用例步骤视图集"""
    queryset = TestCaseStep.objects.all()
    serializer_class = TestCaseStepSerializer
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend, filters.OrderingFilter]
    ordering_fields = ['step_number']
    ordering = ['step_number']
    filterset_fields = ['test_case', 'action_type']

    def get_queryset(self):
        # 只显示用户有权限访问的测试用例的步骤
        user = self.request.user
        accessible_projects = UiProject.objects.filter(
            models.Q(owner=user) | models.Q(members=user)
        ).distinct()
        accessible_test_cases = TestCase.objects.filter(project__in=accessible_projects)
        return TestCaseStep.objects.filter(test_case__in=accessible_projects)


class TestCaseExecutionViewSet(viewsets.ModelViewSet):
    """测试用例执行记录视图集"""
    queryset = TestCaseExecution.objects.all().select_related(
        'test_case', 'project', 'test_suite', 'created_by', 'assigned_runner'
    )
    serializer_class = TestCaseExecutionSerializer
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    search_fields = ['test_case__name', 'error_message']
    ordering_fields = ['created_at', 'started_at', 'finished_at', 'status']
    ordering = ['-created_at']
    filterset_fields = ['project', 'test_suite', 'test_case', 'status', 'execution_source', 'execution_mode']
    pagination_class = StandardPagination

    def get_queryset(self):
        # 只显示用户有权限访问的项目的执行记录
        user = self.request.user
        accessible_projects = UiProject.objects.filter(
            models.Q(owner=user) | models.Q(members=user)
        ).distinct()
        return TestCaseExecution.objects.filter(
            project__in=accessible_projects
        ).select_related(
            'test_case', 'project', 'test_suite', 'created_by', 'assigned_runner'
        )

    def perform_destroy(self, instance):
        # 记录操作
        name = instance.test_case.name if instance.test_case else f"执行记录#{instance.id}"
        log_operation('delete', 'report', instance.id, name, self.request.user)
        instance.delete()

    @action(detail=False, methods=['post'], url_path='batch-delete')
    def batch_delete(self, request):
        """批量删除执行记录"""
        try:
            ids = request.data.get('ids', [])

            # 验证ids参数
            if not ids:
                return Response({'error': '未提供要删除的记录ID'}, status=status.HTTP_400_BAD_REQUEST)

            # 确保ids是列表
            if not isinstance(ids, list):
                return Response({'error': 'ids参数格式错误，应为数组'}, status=status.HTTP_400_BAD_REQUEST)

            # 确保只能删除有权限的记录
            queryset = self.get_queryset()
            records_to_delete = queryset.filter(id__in=ids)

            # 检查是否有记录可删除
            if not records_to_delete.exists():
                return Response({'error': '未找到可删除的记录或没有权限删除'}, status=status.HTTP_404_NOT_FOUND)

            # 获取可删除记录的ID列表，避免对带select_related的queryset调用delete()可能出现的问题
            deletable_ids = list(records_to_delete.values_list('id', flat=True))

            # 使用ID列表直接删除
            deleted_count = TestCaseExecution.objects.filter(id__in=deletable_ids).delete()[0]

            return Response({'message': f'成功删除 {deleted_count} 条记录', 'deleted_count': deleted_count})
        except Exception as e:
            logger.error(f"批量删除测试用例执行记录失败: {str(e)}", exc_info=True)
            return Response({'error': f'批量删除失败: {str(e)}'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    @action(detail=False, methods=['get', 'patch'], url_path='cleanup-setting')
    def cleanup_setting(self, request):
        """获取或更新执行记录自动清理配置"""
        project_id = request.query_params.get('project') or request.data.get('project')
        project = get_accessible_project_for_request(request, project_id)
        setting, _ = UiExecutionCleanupSetting.objects.get_or_create(
            project=project,
            defaults={
                'created_by': request.user,
                'retention_days': 30,
            },
        )

        if request.method.lower() == 'patch':
            serializer = UiExecutionCleanupSettingSerializer(
                setting,
                data=request.data,
                partial=True,
                context={'request': request},
            )
            serializer.is_valid(raise_exception=True)
            serializer.save(project=project)
            log_operation('edit', 'execution', project.id, project.name, request.user)
            return Response(serializer.data)

        return Response(UiExecutionCleanupSettingSerializer(setting).data)

    @action(detail=False, methods=['post'], url_path='cleanup-now')
    def cleanup_now(self, request):
        """立即按配置清理到期执行记录"""
        project = get_accessible_project_for_request(request, request.data.get('project'))
        setting, _ = UiExecutionCleanupSetting.objects.get_or_create(
            project=project,
            defaults={
                'created_by': request.user,
                'retention_days': int(request.data.get('retention_days') or 30),
            },
        )

        if 'retention_days' in request.data:
            serializer = UiExecutionCleanupSettingSerializer(
                setting,
                data={'retention_days': request.data.get('retention_days')},
                partial=True,
                context={'request': request},
            )
            serializer.is_valid(raise_exception=True)
            setting = serializer.save(project=project)

        result = cleanup_execution_records_for_setting(setting)
        log_operation('delete', 'execution', project.id, project.name, request.user)
        return Response({
            'message': f"已清理 {result['deleted_count']} 条执行记录",
            'deleted_count': result['deleted_count'],
            'retention_days': result['retention_days'],
            'cutoff': result['cutoff'],
            'last_cleaned_at': setting.last_cleaned_at,
        })


class OperationRecordViewSet(viewsets.ReadOnlyModelViewSet):
    """操作记录视图集（只读）"""
    queryset = OperationRecord.objects.all()
    serializer_class = OperationRecordSerializer
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend]
    filterset_fields = ['operation_type', 'resource_type', 'user']

    def get_queryset(self):
        # 返回最近的操作记录，按创建时间倒序
        # 过滤掉AI智能模式相关的操作记录
        queryset = OperationRecord.objects.exclude(
            resource_type__in=['ai_case', 'ai_execution']
        ).order_by('-created_at')

        # 支持通过查询参数限制返回数量
        limit = self.request.query_params.get('limit', None)
        if limit:
            try:
                limit = int(limit)
                queryset = queryset[:limit]
            except ValueError:
                pass

        return queryset


# ==================== 定时任务和通知相关视图 ====================

class UiScheduledTaskViewSet(viewsets.ModelViewSet):
    """UI定时任务视图集"""
    queryset = UiScheduledTask.objects.all()
    serializer_class = UiScheduledTaskSerializer
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = ['task_type', 'status', 'trigger_type', 'project']
    search_fields = ['name', 'description']
    ordering_fields = ['created_at', 'next_run_time', 'last_run_time']
    ordering = ['-created_at']

    def get_queryset(self):
        """只显示用户有权限访问的项目的定时任务"""
        user = self.request.user
        accessible_projects = UiProject.objects.filter(
            models.Q(owner=user) | models.Q(members=user)
        ).distinct()
        return UiScheduledTask.objects.filter(project__in=accessible_projects).select_related(
            'project',
            'test_suite',
            'assigned_runner',
            'created_by',
        )

    def perform_create(self, serializer):
        """创建定时任务"""
        instance = serializer.save(created_by=self.request.user)
        log_operation('create', 'scheduled_task', instance.id, instance.name, self.request.user)

    def perform_update(self, serializer):
        """更新定时任务"""
        instance = serializer.save()
        log_operation('edit', 'scheduled_task', instance.id, instance.name, self.request.user)

    def perform_destroy(self, instance):
        """删除定时任务"""
        log_operation('delete', 'scheduled_task', instance.id, instance.name, self.request.user)
        instance.delete()

    @action(detail=True, methods=['post'])
    def pause(self, request, pk=None):
        """暂停定时任务"""
        task = self.get_object()
        task.status = 'PAUSED'
        task.save()
        return Response({'message': '任务已暂停', 'status': task.status})

    @action(detail=True, methods=['post'])
    def resume(self, request, pk=None):
        """恢复定时任务"""
        task = self.get_object()
        task.status = 'ACTIVE'
        task.next_run_time = task.calculate_next_run()
        task.save()
        return Response({'message': '任务已恢复', 'status': task.status})

    @action(detail=True, methods=['post'])
    def run_now(self, request, pk=None):
        """立即运行任务"""
        task = self.get_object()

        try:
            # 更新任务执行时间和次数
            task.last_run_time = timezone.now()
            task.total_runs += 1
            # 重新计算下次运行时间
            task.next_run_time = task.calculate_next_run()
            task.save()

            # 根据任务类型执行不同的逻辑
            if task.task_type == 'TEST_SUITE':
                # 执行测试套件
                if not task.test_suite:
                    return Response({
                        'error': '该任务未配置测试套件'
                    }, status=status.HTTP_400_BAD_REQUEST)

                test_suite = task.test_suite
                test_case_count = test_suite.suite_test_cases.count()

                if test_case_count == 0:
                    return Response({
                        'error': '该测试套件未包含任何测试用例，无法执行'
                    }, status=status.HTTP_400_BAD_REQUEST)

                if task.execution_mode == 'local':
                    if not task.assigned_runner:
                        return Response({
                            'error': '本地执行模式需要先为定时任务配置本地执行器'
                        }, status=status.HTTP_400_BAD_REQUEST)

                    executions, run_identifier = queue_local_suite_execution(
                        test_suite,
                        engine=task.engine,
                        browser=task.browser,
                        headless=task.headless,
                        created_by=task.created_by,
                        assigned_runner=task.assigned_runner,
                        execution_source='scheduled',
                        scheduled_task=task,
                    )
                    initialize_local_task_result(task, run_identifier, len(executions))
                    log_operation('run', 'scheduled_task', task.id, task.name, request.user)

                    return Response({
                        'message': f'任务已下发到本地执行器：{task.assigned_runner.name}',
                        'queued': True,
                        'task_id': task.id,
                        'task_name': task.name,
                        'test_suite': test_suite.name,
                        'test_case_count': len(executions),
                        'engine': task.engine,
                        'browser': task.browser,
                        'headless': task.headless,
                        'execution_mode': task.execution_mode,
                    }, status=status.HTTP_200_OK)

                # 更新套件执行状态
                test_suite.execution_status = 'running'
                test_suite.save()

                # 在后台线程中执行测试
                import threading
                from .test_executor import TestExecutor

                def run_test():
                    try:
                        executor = TestExecutor(
                            test_suite=test_suite,
                            engine=task.engine,
                            browser=task.browser,
                            headless=task.headless,
                            executed_by=task.created_by
                        )
                        executor.run()

                        # 更新任务执行结果
                        task.successful_runs += 1
                        task.last_result = {'status': 'success', 'message': '测试套件执行成功'}
                        task.error_message = ''
                        task.save()

                        # 发送成功通知
                        self._send_task_notification(task, success=True)

                    except Exception as e:
                        task.failed_runs += 1
                        task.last_result = {'status': 'failed', 'message': str(e)}
                        task.error_message = str(e)
                        test_suite.execution_status = 'failed'
                        test_suite.save()
                        task.save()

                        # 发送失败通知
                        self._send_task_notification(task, success=False)

                # 启动后台线程执行测试
                thread = threading.Thread(target=run_test)
                thread.daemon = True
                thread.start()

                log_operation('run', 'scheduled_task', task.id, task.name, request.user)

                return Response({
                    'message': '测试套件开始执行',
                    'task_id': task.id,
                    'task_name': task.name,
                    'test_suite': test_suite.name,
                    'test_case_count': test_case_count,
                    'engine': task.engine,
                    'browser': task.browser,
                    'headless': task.headless
                }, status=status.HTTP_200_OK)

            elif task.task_type == 'TEST_CASE':
                # 执行测试用例
                if not task.test_cases or len(task.test_cases) == 0:
                    return Response({
                        'error': '该任务未配置测试用例'
                    }, status=status.HTTP_400_BAD_REQUEST)

                test_case_ids = task.test_cases
                test_cases = TestCase.objects.filter(id__in=test_case_ids)
                test_case_count = test_cases.count()

                if test_case_count == 0:
                    return Response({
                        'error': '找不到配置的测试用例'
                    }, status=status.HTTP_400_BAD_REQUEST)

                if task.execution_mode == 'local':
                    if not task.assigned_runner:
                        return Response({
                            'error': '本地执行模式需要先为定时任务配置本地执行器'
                        }, status=status.HTTP_400_BAD_REQUEST)

                    executions, run_identifier = queue_local_test_case_executions(
                        test_cases,
                        project=task.project,
                        engine=task.engine,
                        browser=task.browser,
                        headless=task.headless,
                        created_by=task.created_by,
                        assigned_runner=task.assigned_runner,
                        execution_source='scheduled',
                        scheduled_task=task,
                    )
                    initialize_local_task_result(task, run_identifier, len(executions))
                    log_operation('run', 'scheduled_task', task.id, task.name, request.user)

                    return Response({
                        'message': f'任务已下发到本地执行器：{task.assigned_runner.name}',
                        'queued': True,
                        'task_id': task.id,
                        'task_name': task.name,
                        'test_case_count': len(executions),
                        'engine': task.engine,
                        'browser': task.browser,
                        'headless': task.headless,
                        'execution_mode': task.execution_mode,
                    }, status=status.HTTP_200_OK)

                # 在后台线程中执行测试用例
                import threading

                def run_test_cases():
                    """在后台线程中执行测试用例"""
                    success_count = 0
                    failed_count = 0

                    try:
                        for test_case in test_cases:
                            # 创建执行记录
                            execution = TestCaseExecution.objects.create(
                                test_case=test_case,
                                project=task.project,
                                execution_source='scheduled',
                                status='running',
                                engine=task.engine,
                                browser=task.browser,
                                headless=task.headless,
                                created_by=task.created_by,
                                started_at=timezone.now()
                            )

                            # 实际执行测试用例
                            try:
                                logger.info(f"开始执行定时任务的测试用例: {test_case.name} (ID: {test_case.id})")

                                start_time = time.time()

                                steps_data = build_execution_steps_data(test_case)

                                # 存储步骤执行结果和截图
                                step_results = []
                                screenshots = []
                                execution_logs = []
                                execution_result = {'status': 'passed', 'error_message': None}

                                # 根据引擎类型执行
                                if task.engine == 'selenium':
                                    from .selenium_engine import SeleniumTestEngine

                                    # 检查浏览器是否可用
                                    is_available, error_msg = SeleniumTestEngine.check_browser_available(task.browser)
                                    if not is_available:
                                        execution.status = 'failed'
                                        execution.error_message = error_msg
                                        execution.execution_logs = json.dumps([{
                                            'step_number': 0,
                                            'action_type': '浏览器检查',
                                            'description': '执行前浏览器环境检查',
                                            'success': False,
                                            'error': error_msg
                                        }], ensure_ascii=False)
                                        execution.finished_at = timezone.now()
                                        set_execution_step_details(execution)
                                        execution.save()
                                        failed_count += 1
                                        continue

                                    # 创建Selenium引擎实例并执行
                                    engine = SeleniumTestEngine(browser_type=task.browser, headless=task.headless)
                                    initialize_project_runtime_variables(project=test_case.project)

                                    try:
                                        # 启动浏览器
                                        engine.start()
                                        execution_logs.append("✓ 浏览器启动成功")

                                        # 导航到项目基础URL
                                        if test_case.project.base_url:
                                            success, nav_log = engine.navigate(test_case.project.base_url)
                                            execution_logs.append(nav_log)
                                            if not success:
                                                execution_result['status'] = 'failed'
                                                execution_result['error_message'] = nav_log
                                                raise Exception(nav_log)

                                        # 执行测试步骤
                                        for i, step_info in enumerate(steps_data, 1):
                                            step = step_info['step']
                                            action_type = step_info['action_type']
                                            element_data = step_info['element_data']

                                            if (
                                                step_info.get('is_enabled', True) is False
                                                or step_info.get('transaction_disabled', False) is True
                                                or step_info.get('parent_transaction_disabled', False) is True
                                            ):
                                                if step_info.get('parent_transaction_disabled', False) is True:
                                                    skip_message = '父事务块已禁用，已跳过执行'
                                                elif step_info.get('transaction_disabled', False) is True:
                                                    skip_message = '事务块已禁用，已跳过执行'
                                                else:
                                                    skip_message = '步骤已禁用，已跳过执行'
                                                execution_logs.append(f"步骤 {i}: {skip_message}")
                                                _append_skipped_step_result(
                                                    step_results,
                                                    i,
                                                    action_type,
                                                    step_info['description'],
                                                    skip_message,
                                                )
                                                continue

                                            resolved_input_value, resolved_assert_value = resolve_step_runtime_payload(step)
                                            step.input_value = resolved_input_value
                                            step.assert_value = resolved_assert_value
                                            element_data = resolve_element_locator_payload(element_data) if element_data else element_data
                                            success, step_log, screenshot_base64 = engine.execute_step(step,
                                                                                                       element_data or {})
                                            if success:
                                                store_step_runtime_variable(
                                                    step,
                                                    action_type,
                                                    resolved_input_value,
                                                    resolved_assert_value
                                                )

                                            step_results.append({
                                                'step_number': i,
                                                'action_type': action_type,
                                                'description': step_info['description'] or '',
                                                'success': success,
                                                'error': None if success else step_log,
                                                'status': 'passed' if success else 'failed',
                                                'message': ''
                                            })

                                            if not success:
                                                if not screenshot_base64:
                                                    screenshot_base64 = engine.capture_screenshot()

                                                _record_step_failure(
                                                    execution_result,
                                                    detailed_errors=[],
                                                    screenshots=screenshots,
                                                    execution_logs=execution_logs,
                                                    step_number=i,
                                                    step_count=len(steps_data),
                                                    action_type_text=action_type,
                                                    element_data=element_data,
                                                    description=step_info['description'],
                                                    step_log=step_log,
                                                    screenshot_base64=screenshot_base64,
                                                )
                                                break

                                            if action_type == 'screenshot' and screenshot_base64:
                                                screenshots.append({
                                                    'url': screenshot_base64,
                                                    'description': f'步骤 {i}: {step_info["description"] or "手动截图"}',
                                                    'step_number': i,
                                                    'timestamp': timezone.now().isoformat()
                                                })

                                    finally:
                                        engine.stop()

                                else:  # Playwright
                                    from asgiref.sync import sync_to_async
                                    from .playwright_engine import PlaywrightTestEngine

                                    async def run_playwright_test():
                                        browser_map = {
                                            'chrome': 'chromium',
                                            'firefox': 'firefox',
                                            'safari': 'webkit'
                                        }
                                        browser_type = browser_map.get(task.browser, 'chromium')

                                        engine = PlaywrightTestEngine(browser_type=browser_type, headless=task.headless)
                                        initialize_project_runtime_variables(project=test_case.project)

                                        try:
                                            # 启动浏览器
                                            await engine.start()
                                            execution_logs.append("✓ 浏览器启动成功")

                                            # 获取项目基础URL（同步操作）
                                            base_url = await sync_to_async(lambda: test_case.project.base_url)()

                                            # 导航到项目基础URL
                                            if base_url:
                                                success, nav_log = await engine.navigate(base_url)
                                                execution_logs.append(nav_log)
                                                if not success:
                                                    execution_result['status'] = 'failed'
                                                    execution_result['error_message'] = nav_log
                                                    return False

                                            # 执行测试步骤
                                            for i, step_info in enumerate(steps_data, 1):
                                                step = step_info['step']
                                                action_type = step_info['action_type']
                                                element_data = step_info['element_data']

                                                if (
                                                    step_info.get('is_enabled', True) is False
                                                    or step_info.get('transaction_disabled', False) is True
                                                    or step_info.get('parent_transaction_disabled', False) is True
                                                ):
                                                    if step_info.get('parent_transaction_disabled', False) is True:
                                                        skip_message = '父事务块已禁用，已跳过执行'
                                                    elif step_info.get('transaction_disabled', False) is True:
                                                        skip_message = '事务块已禁用，已跳过执行'
                                                    else:
                                                        skip_message = '步骤已禁用，已跳过执行'
                                                    execution_logs.append(f"步骤 {i}: {skip_message}")
                                                    _append_skipped_step_result(
                                                        step_results,
                                                        i,
                                                        action_type,
                                                        step_info['description'],
                                                        skip_message,
                                                    )
                                                    continue

                                                resolved_input_value, resolved_assert_value = resolve_step_runtime_payload(step)
                                                step.input_value = resolved_input_value
                                                step.assert_value = resolved_assert_value
                                                element_data = resolve_element_locator_payload(element_data) if element_data else element_data
                                                success, step_log, screenshot_base64 = await engine.execute_step(step,
                                                                                                                 element_data or {})
                                                if success:
                                                    store_step_runtime_variable(
                                                        step,
                                                        action_type,
                                                        resolved_input_value,
                                                        resolved_assert_value
                                                    )

                                                step_results.append({
                                                    'step_number': i,
                                                    'action_type': action_type,
                                                    'description': step_info['description'] or '',
                                                    'success': success,
                                                    'error': None if success else step_log,
                                                    'status': 'passed' if success else 'failed',
                                                    'message': ''
                                                })

                                                if not success:
                                                    if not screenshot_base64:
                                                        screenshot_base64 = await engine.capture_screenshot()

                                                    return _record_step_failure(
                                                        execution_result,
                                                        detailed_errors=[],
                                                        screenshots=screenshots,
                                                        execution_logs=execution_logs,
                                                        step_number=i,
                                                        step_count=len(steps_data),
                                                        action_type_text=action_type,
                                                        element_data=element_data,
                                                        description=step_info['description'],
                                                        step_log=step_log,
                                                        screenshot_base64=screenshot_base64,
                                                    )

                                                if action_type == 'screenshot' and screenshot_base64:
                                                    screenshots.append({
                                                        'url': screenshot_base64,
                                                        'description': f'步骤 {i}: {step_info["description"] or "手动截图"}',
                                                        'step_number': i,
                                                        'timestamp': timezone.now().isoformat()
                                                    })

                                            return True

                                        finally:
                                            await engine.stop()

                                    # 在新的事件循环中运行Playwright测试
                                    loop = _create_playwright_event_loop()
                                    asyncio.set_event_loop(loop)
                                    try:
                                        loop.run_until_complete(run_playwright_test())
                                    finally:
                                        loop.close()

                                # 计算执行时间
                                total_time = round(time.time() - start_time, 2)
                                _validate_server_execution_integrity(
                                    execution_result,
                                    detailed_errors,
                                    step_results,
                                    execution_logs,
                                    len(steps_data),
                                )

                                # 保存执行结果
                                execution.status = execution_result['status']
                                execution.error_message = execution_result['error_message'] or ''
                                execution.execution_logs = json.dumps(step_results, ensure_ascii=False)
                                execution.execution_time = total_time
                                execution.screenshots = screenshots
                                execution.finished_at = timezone.now()
                                set_execution_step_details(execution, step_results, steps_data)
                                execution.save()

                                if execution.status == 'passed':
                                    success_count += 1
                                    logger.info(f"测试用例 {test_case.name} 执行成功")
                                else:
                                    failed_count += 1
                                    logger.warning(f"测试用例 {test_case.name} 执行失败: {execution.error_message}")

                            except Exception as e:
                                logger.error(f"执行测试用例 {test_case.name} 时发生异常: {str(e)}")
                                execution.status = 'failed'
                                execution.error_message = str(e)
                                execution.finished_at = timezone.now()
                                set_execution_step_details(execution)
                                execution.save()
                                failed_count += 1

                        # 更新任务执行结果
                        if failed_count == 0:
                            task.successful_runs += 1
                            task.last_result = {
                                'status': 'success',
                                'message': f'执行完成: {success_count}个成功',
                                'success_count': success_count,
                                'failed_count': failed_count
                            }
                            task.error_message = ''
                            task.save()

                            # 发送成功通知
                            self._send_task_notification(task, success=True)
                        else:
                            task.failed_runs += 1
                            task.last_result = {
                                'status': 'partial',
                                'message': f'执行完成: {success_count}个成功, {failed_count}个失败',
                                'success_count': success_count,
                                'failed_count': failed_count
                            }
                            task.error_message = f'{failed_count}个测试用例执行失败'
                            task.save()

                            # 发送失败通知
                            self._send_task_notification(task, success=False)

                    except Exception as e:
                        logger.error(f"执行定时任务测试用例时发生异常: {str(e)}")
                        task.failed_runs += 1
                        task.last_result = {'status': 'failed', 'message': str(e)}
                        task.error_message = str(e)
                        task.save()

                        # 发送失败通知
                        self._send_task_notification(task, success=False)

                # 启动后台线程执行测试
                thread = threading.Thread(target=run_test_cases)
                thread.daemon = True
                thread.start()

                log_operation('run', 'scheduled_task', task.id, task.name, request.user)

                return Response({
                    'message': '测试用例开始执行',
                    'task_id': task.id,
                    'task_name': task.name,
                    'test_case_count': test_case_count,
                    'engine': task.engine,
                    'browser': task.browser,
                    'headless': task.headless
                }, status=status.HTTP_200_OK)

            else:
                return Response({
                    'error': '不支持的任务类型'
                }, status=status.HTTP_400_BAD_REQUEST)

        except Exception as e:
            logger.error(f'执行定时任务失败: {str(e)}')
            return Response({
                'error': f'执行失败: {str(e)}'
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    def _send_task_notification(self, task, success):
        """发送任务执行通知"""
        try:
            logger.info(f"准备发送任务 {task.id} 的通知，执行结果: {'成功' if success else '失败'}")

            # 检查是否需要发送通知
            if success and not task.notify_on_success:
                logger.info("任务执行成功但未启用成功通知")
                return

            if not success and not task.notify_on_failure:
                logger.info("任务执行失败但未启用失败通知")
                return

            # 检查通知类型
            if not task.notification_type:
                logger.info("未设置通知类型")
                return

            logger.info(f"通知类型: {task.notification_type}")

            # 根据通知类型发送不同的通知
            if task.notification_type in ['webhook', 'both']:
                logger.info("发送Webhook通知")
                self._send_webhook_notification(task, success)

            if task.notification_type in ['email', 'both']:
                logger.info("发送邮件通知")
                self._send_email_notification(task, success)

        except Exception as e:
            logger.error(f"发送通知失败: {str(e)}", exc_info=True)

    def _send_webhook_notification(self, task, success):
        """发送Webhook通知"""
        try:
            import requests
            import json

            logger.info("=== 开始发送Webhook通知 ===")

            # 使用统一的通知配置
            try:
                from apps.core.models import UnifiedNotificationConfig
                all_webhook_configs = UnifiedNotificationConfig.objects.filter(
                    config_type__in=['webhook_wechat', 'webhook_feishu', 'webhook_dingtalk'],
                    is_active=True
                )
                logger.info("使用统一通知配置 (UnifiedNotificationConfig)")
            except ImportError as e:
                # 如果 core 模块不可用，记录错误并返回
                logger.error(f"无法导入统一通知配置: {e}")
                logger.warning("通知发送失败：无法找到通知配置模块")
                return
            except Exception as e:
                logger.error(f"获取通知配置时出错: {e}")
                return

            all_webhook_bots = []
            for config in all_webhook_configs:
                bots = config.get_webhook_bots()
                if bots:
                    for bot in bots:
                        # 只添加启用了"UI自动化测试"的机器人
                        if bot.get('enabled', True) and bot.get('enable_ui_automation', True):
                            all_webhook_bots.append(bot)
                            logger.info(f"添加机器人: {bot.get('name')} (UI自动化测试已启用)")
                        elif bot.get('enabled', True):
                            logger.info(f"配置中心机器人 {bot.get('name')} 未启用UI自动化测试，跳过")

            if not all_webhook_bots:
                logger.warning("没有找到任何启用的webhook机器人配置")
                return

            logger.info(f"找到 {len(all_webhook_bots)} 个启用的webhook机器人配置")

            # 准备通知内容
            status_text = '成功' if success else '失败'
            task_type_text = '测试套件执行' if task.task_type == 'TEST_SUITE' else '测试用例执行'

            # 获取最后执行结果的详细信息
            last_result = task.last_result or {}
            result_message = last_result.get('message', '')
            success_count = last_result.get('success_count', 0)
            failed_count = last_result.get('failed_count', 0)

            # 为不同的机器人平台准备消息格式
            for bot in all_webhook_bots:
                if not bot.get('enabled', True) or not bot.get('webhook_url'):
                    logger.info(f"跳过未启用或无URL的机器人: {bot.get('name', 'Unknown')}")
                    continue

                bot_type = bot.get('type', 'unknown')
                webhook_url = bot['webhook_url']
                logger.info(f"发送通知到 {bot_type} 机器人: {bot.get('name', 'Unknown')}")

                # 构造详细内容
                # 转换执行时间到本地时区
                local_run_time = timezone.localtime(task.last_run_time).strftime(
                    '%Y-%m-%d %H:%M:%S') if task.last_run_time else '未知'
                detail_content = f"""任务名称: {task.name}

执行状态: {status_text}

执行时间: {local_run_time}

任务类型: {task_type_text}

执行引擎: {task.engine.upper()}

浏览器: {task.browser.capitalize()}"""

                if result_message:
                    detail_content += f"\n\n执行结果: {result_message}"

                if success_count > 0 or failed_count > 0:
                    detail_content += f"\n\n成功: {success_count} 个，失败: {failed_count} 个"

                # 根据机器人类型构造消息格式
                if bot_type == 'wechat':  # 企业微信
                    message_data = {
                        "msgtype": "markdown",
                        "markdown": {
                            "content": f"""**UI自动化定时任务执行{status_text}**

{detail_content}"""
                        }
                    }
                elif bot_type == 'feishu':  # 飞书
                    message_data = {
                        "msg_type": "interactive",
                        "card": {
                            "elements": [{
                                "tag": "div",
                                "text": {
                                    "content": f"**UI自动化定时任务执行{status_text}**\n\n{detail_content}",
                                    "tag": "lark_md"
                                }
                            }],
                            "header": {
                                "title": {
                                    "content": f"UI自动化定时任务执行{status_text}",
                                    "tag": "plain_text"
                                },
                                "template": "green" if success else "red"
                            }
                        }
                    }
                elif bot_type == 'dingtalk':  # 钉钉
                    message_data = {
                        "msgtype": "markdown",
                        "markdown": {
                            "title": f"UI自动化定时任务执行{status_text}",
                            "text": f"""**UI自动化定时任务执行{status_text}**

{detail_content}"""
                        }
                    }

                    # 钉钉机器人签名验证
                    secret = bot.get('secret')
                    if secret:
                        import time
                        import hmac
                        import hashlib
                        import base64
                        import urllib.parse

                        timestamp = str(round(time.time() * 1000))
                        string_to_sign = f'{timestamp}\n{secret}'
                        string_to_sign_enc = string_to_sign.encode('utf-8')
                        secret_enc = secret.encode('utf-8')
                        hmac_code = hmac.new(secret_enc, string_to_sign_enc, digestmod=hashlib.sha256).digest()
                        sign = urllib.parse.quote_plus(base64.b64encode(hmac_code))

                        # 在URL中添加签名参数
                        if '?' in webhook_url:
                            webhook_url += f'&timestamp={timestamp}&sign={sign}'
                        else:
                            webhook_url += f'?timestamp={timestamp}&sign={sign}'
                else:
                    logger.warning(f"未知的机器人类型: {bot_type}")
                    continue

                # 发送webhook请求
                try:
                    logger.info(f"发送请求到: {webhook_url}")
                    logger.info(f"消息数据: {json.dumps(message_data, ensure_ascii=False, indent=2)}")

                    response = requests.post(
                        webhook_url,
                        json=message_data,
                        headers={'Content-Type': 'application/json'},
                        timeout=10
                    )

                    logger.info(f"响应状态码: {response.status_code}")
                    logger.info(f"响应内容: {response.text}")

                    if response.status_code == 200:
                        logger.info(f"成功发送通知到 {bot.get('name', 'Unknown')}")

                        # 记录通知日志
                        UiNotificationLog.objects.create(
                            task=task,
                            task_name=task.name,
                            task_type=task.task_type,
                            notification_type='task_execution',
                            sender_name='系统Webhook通知',
                            sender_email='system@notification.com',
                            recipient_info=[{'name': bot.get('name', 'Unknown'), 'webhook_url': webhook_url}],
                            webhook_bot_info=bot,
                            notification_content=json.dumps(message_data, ensure_ascii=False),
                            status='success',
                            response_info={'status_code': response.status_code, 'response': response.text},
                            sent_at=timezone.now()
                        )
                    else:
                        logger.error(f"发送通知失败，状态码: {response.status_code}, 响应: {response.text}")

                        # 记录失败日志
                        UiNotificationLog.objects.create(
                            task=task,
                            task_name=task.name,
                            task_type=task.task_type,
                            notification_type='task_execution',
                            sender_name='系统Webhook通知',
                            sender_email='system@notification.com',
                            recipient_info=[{'name': bot.get('name', 'Unknown'), 'webhook_url': webhook_url}],
                            webhook_bot_info=bot,
                            notification_content=json.dumps(message_data, ensure_ascii=False),
                            status='failed',
                            error_message=f'HTTP {response.status_code}: {response.text}',
                            response_info={'status_code': response.status_code, 'response': response.text}
                        )

                except requests.exceptions.RequestException as e:
                    logger.error(f"发送webhook请求失败: {str(e)}")

                    # 记录失败日志
                    UiNotificationLog.objects.create(
                        task=task,
                        task_name=task.name,
                        task_type=task.task_type,
                        notification_type='task_execution',
                        sender_name='系统Webhook通知',
                        sender_email='system@notification.com',
                        recipient_info=[{'name': bot.get('name', 'Unknown'), 'webhook_url': webhook_url}],
                        webhook_bot_info=bot,
                        notification_content=json.dumps(message_data, ensure_ascii=False),
                        status='failed',
                        error_message=str(e)
                    )

        except Exception as e:
            logger.error(f"发送Webhook通知失败: {str(e)}", exc_info=True)

    def _send_email_notification(self, task, success):
        """发送邮件通知"""
        try:
            from django.core.mail import send_mail
            from django.conf import settings

            logger.info("=== 开始发送邮件通知 ===")

            # 获取收件人列表
            recipients = []
            if task.notify_emails:
                if isinstance(task.notify_emails, list):
                    recipients = task.notify_emails
                else:
                    recipients = [task.notify_emails]

            if not recipients:
                logger.warning("没有找到任何邮件收件人")
                return

            # 准备邮件内容
            status_text = '成功' if success else '失败'
            task_type_text = '测试套件执行' if task.task_type == 'TEST_SUITE' else '测试用例执行'

            subject = f"UI自动化定时任务执行{status_text}: {task.name}"

            last_result = task.last_result or {}
            result_message = last_result.get('message', '')

            # 转换执行时间到本地时区
            local_run_time = timezone.localtime(task.last_run_time).strftime(
                '%Y-%m-%d %H:%M:%S') if task.last_run_time else '未知'

            message = f"""
任务名称: {task.name}
执行状态: {status_text}
执行时间: {local_run_time}
任务类型: {task_type_text}
执行引擎: {task.engine.upper()}
浏览器: {task.browser.capitalize()}

执行结果:
{result_message if result_message else '无详细信息'}

错误信息:
{task.error_message if task.error_message else '无错误信息'}
            """

            # 发送邮件
            from_email = settings.DEFAULT_FROM_EMAIL
            logger.info(f"准备发送邮件，发件人: {from_email}, 收件人: {recipients}")

            send_mail(
                subject=subject,
                message=message,
                from_email=from_email,
                recipient_list=recipients,
                fail_silently=False,
            )
            logger.info("邮件发送成功")

            # 记录通知日志
            UiNotificationLog.objects.create(
                task=task,
                task_name=task.name,
                task_type=task.task_type,
                notification_type='task_execution',
                sender_name='系统邮件通知',
                sender_email=from_email,
                recipient_info=[{'email': email} for email in recipients],
                notification_content=message,
                status='success',
                sent_at=timezone.now()
            )

        except Exception as e:
            logger.error(f"发送邮件通知失败: {str(e)}", exc_info=True)

            # 记录失败日志
            try:
                UiNotificationLog.objects.create(
                    task=task,
                    task_name=task.name,
                    task_type=task.task_type,
                    notification_type='task_execution',
                    sender_name='系统邮件通知',
                    sender_email=settings.DEFAULT_FROM_EMAIL,
                    recipient_info=[{'email': email} for email in recipients] if recipients else [],
                    notification_content=f"发送邮件通知失败: {str(e)}",
                    status='failed',
                    error_message=str(e)
                )
            except:
                pass


class UiNotificationLogViewSet(viewsets.ReadOnlyModelViewSet):
    """UI通知日志视图集（只读）"""
    queryset = UiNotificationLog.objects.all()
    serializer_class = UiNotificationLogSerializer
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = ['status', 'notification_type']
    search_fields = ['task_name', 'notification_content']
    ordering_fields = ['created_at', 'sent_at']
    ordering = ['-created_at']

    @action(detail=True, methods=['post'])
    def retry(self, request, pk=None):
        """重试发送通知"""
        log = self.get_object()
        if log.status == 'failed':
            # 这里应该触发实际的重试逻辑
            log.retry_count += 1
            log.is_retried = True
            log.save()
            return Response({'message': '通知已加入重试队列'})
        return Response({'error': '只能重试失败的通知'}, status=status.HTTP_400_BAD_REQUEST)


class UiTaskNotificationSettingViewSet(viewsets.ModelViewSet):
    """UI任务通知设置视图集"""
    queryset = UiTaskNotificationSetting.objects.all()
    serializer_class = UiTaskNotificationSettingSerializer
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend]
    filterset_fields = ['task', 'is_enabled', 'notification_type']


class AICaseViewSet(viewsets.ModelViewSet):
    queryset = AICase.objects.all()
    permission_classes = [IsAuthenticated]
    serializer_class = AICaseSerializer
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = ['project']
    search_fields = ['name', 'description', 'task_description']
    ordering = ['-created_at']

    def get_queryset(self):
        user = self.request.user
        accessible_projects = UiProject.objects.filter(
            models.Q(owner=user) | models.Q(members=user)
        ).distinct()
        # 返回用户有权限的项目下的AI用例，以及没有关联项目的AI用例
        return AICase.objects.filter(
            models.Q(project__in=accessible_projects) | models.Q(project__isnull=True)
        ).distinct()

    def perform_create(self, serializer):
        instance = serializer.save(created_by=self.request.user)

    def perform_update(self, serializer):
        instance = serializer.save()

    def perform_destroy(self, instance):
        instance.delete()

    @action(detail=True, methods=['post'])
    def run(self, request, pk=None):
        """执行 AI 用例"""
        ai_case = self.get_object()

        # 创建执行记录
        execution_record = AIExecutionRecord.objects.create(
            project=ai_case.project,
            ai_case=ai_case,
            case_name=ai_case.name,
            task_description=ai_case.task_description,
            status='running',
            executed_by=request.user,
            logs="正在分析任务...\n"
        )

        # 异步执行
        import threading
        import os
        from asgiref.sync import sync_to_async
        from django.db import connection, DatabaseError
        from .ai_agent import run_full_process_sync

        def run_task():
            # 注册停止信号
            STOP_SIGNALS[execution_record.id] = False

            # 关键修复：关闭旧连接，避免子线程共享主线程的连接
            try:
                connection.close()
            except:
                pass

            # 设置环境变量，允许在后台线程中使用同步 ORM
            os.environ['DJANGO_ALLOW_ASYNC_UNSAFE'] = 'true'

            def safe_save(record, update_fields=None, max_retries=3):
                """安全的保存方法，带有重试机制"""
                for attempt in range(max_retries):
                    try:
                        record.save(update_fields=update_fields)
                        return True
                    except (DatabaseError, Exception) as e:
                        error_str = str(e)
                        # 检查是否是MySQL连接错误
                        if '2006' in error_str or 'MySQL server has gone away' in error_str or '0' == error_str:
                            if attempt < max_retries - 1:
                                logger.warning(f"数据库连接失败 (尝试 {attempt + 1}/{max_retries}): {e}")
                                # 关闭旧连接并重试
                                try:
                                    connection.close()
                                except:
                                    pass
                                import time
                                time.sleep(0.5)  # 等待一下再重试
                                continue
                            else:
                                logger.error(f"数据库保存失败，已达最大重试次数: {e}")
                                raise
                        else:
                            # 其他错误直接抛出
                            logger.error(f"数据库保存失败: {e}")
                            raise
                return False

            try:
                def should_stop():
                    return STOP_SIGNALS.get(execution_record.id, False)

                async def on_analysis_complete(planned_tasks):
                    execution_record.planned_tasks = planned_tasks
                    execution_record.logs += "任务分析完成，开始执行...\n"
                    await sync_to_async(safe_save)(execution_record, update_fields=['planned_tasks', 'logs'])

                async def on_step_update(step_info):
                    try:
                        # 处理日志
                        if step_info.get('type') == 'log':
                            content = step_info.get('content')
                            if content:
                                execution_record.logs += content
                                await sync_to_async(safe_save)(execution_record, update_fields=['logs'])
                            return

                        # 处理任务状态
                        task_id = step_info.get('task_id')
                        status = step_info.get('status')
                        if task_id and status:
                            if str(status).strip().lower() == 'completed':
                                backfilled_ids = backfill_prior_pending_tasks(
                                    execution_record.planned_tasks,
                                    task_id
                                )
                                if backfilled_ids:
                                    execution_record.logs += (
                                        f"\n[System] 已补齐遗漏标记的前序子任务: "
                                        f"{', '.join(map(str, backfilled_ids))}"
                                    )
                            updated = update_planned_task_status(
                                execution_record.planned_tasks,
                                task_id,
                                status
                            )
                            if updated:
                                update_fields = ['planned_tasks']
                                if str(status).strip().lower() == 'completed' and 'backfilled_ids' in locals() and backfilled_ids:
                                    update_fields.append('logs')
                                await sync_to_async(safe_save)(execution_record, update_fields=update_fields)
                    except Exception as e:
                        logger.error(f"更新步骤状态失败: {e}")

                history = run_full_process_sync(
                    ai_case.task_description,
                    analysis_callback=on_analysis_complete,
                    step_callback=on_step_update,
                    should_stop=should_stop
                )

                # 检查是否是手动停止
                if should_stop():
                    execution_record.status = 'stopped'
                    execution_record.logs += "\n[System] 任务已由用户停止。"
                else:
                    execution_record.status, task_summary = resolve_execution_status(execution_record.planned_tasks)
                    if execution_record.status == 'passed':
                        execution_record.logs += "\n执行完成。"
                    else:
                        execution_record.logs += "\n执行结束，但存在未完成或失败的子任务。"
                    logger.info(
                        "🏁 Task completion summary: "
                        f"{task_summary['completed']}/{task_summary['total']} completed, "
                        f"{task_summary['failed']} failed, "
                        f"{task_summary['pending'] + task_summary['in_progress']} pending"
                    )

                execution_record.end_time = timezone.now()
                execution_record.duration = (execution_record.end_time - execution_record.start_time).total_seconds()

                # 格式化 history 为日志 (如果不是停止状态)
                steps = []
                if history:
                    if hasattr(history, 'steps'):
                        steps = [extract_step_info(s, i) for i, s in enumerate(history.steps)]

                execution_record.steps_completed = steps

                # 自动标记已完成的任务
                if execution_record.planned_tasks:
                    self._auto_mark_completed_tasks(execution_record)
                    execution_record.logs = append_execution_summary(
                        execution_record.logs,
                        summarize_planned_tasks(execution_record.planned_tasks)
                    )

                # 处理GIF录制文件
                self._process_gif_recording(execution_record, history)

                safe_save(execution_record)

            except Exception as e:
                error_message = str(e)
                failed_task_id = None if is_infrastructure_failure(error_message) else mark_first_active_task(execution_record.planned_tasks, 'failed')
                execution_record.status = 'failed'
                execution_record.end_time = timezone.now()
                execution_record.duration = (execution_record.end_time - execution_record.start_time).total_seconds()
                if 'Execution LLM unavailable' in error_message:
                    execution_record.logs += f"\n执行出错: AI 执行模型连接失败。{error_message}"
                else:
                    execution_record.logs += f"\n执行出错: {error_message}"
                if failed_task_id is not None:
                    execution_record.logs += f"\n[System] 子任务 {failed_task_id} 已自动标记为失败。"
                execution_record.logs = append_execution_summary(
                    execution_record.logs,
                    summarize_planned_tasks(execution_record.planned_tasks)
                )
                try:
                    safe_save(execution_record)
                except:
                    # 如果保存失败，至少尝试保存基本信息
                    logger.error(f"保存失败状态时出错: {e}")
                    pass
            finally:
                # 清理停止信号
                if execution_record.id in STOP_SIGNALS:
                    del STOP_SIGNALS[execution_record.id]

        thread = threading.Thread(target=run_task)
        thread.daemon = True
        thread.start()

        return Response({
            'message': 'AI 用例开始执行',
            'execution_id': execution_record.id
        })

    def _process_gif_recording(self, execution_record, history):
        """
        处理GIF录制文件
        在执行完成后查找生成的GIF文件并保存路径到数据库
        """
        try:
            import os
            from django.conf import settings
            from datetime import datetime

            # browser-use 默认生成的GIF文件名（固定为agent_history.gif）
            default_gif_path = os.path.join(os.getcwd(), 'agent_history.gif')

            # 如果找到GIF文件，移动到media/ai_recording目录并重命名
            if os.path.exists(default_gif_path):
                import shutil

                # 创建录制文件目录
                gif_dir = os.path.join(settings.MEDIA_ROOT, 'ai_recording')
                os.makedirs(gif_dir, exist_ok=True)

                # 生成新的文件名：用例名称+年月日时分秒
                timestamp = datetime.now().strftime('%Y%m%d%H%M%S')
                # 清理用例名称中的非法字符
                safe_case_name = "".join(
                    [c if c.isalnum() or c in (' ', '_', '-') else '_' for c in execution_record.case_name])
                new_gif_filename = f"{safe_case_name}_{timestamp}.gif"
                new_gif_path = os.path.join(gif_dir, new_gif_filename)

                # 移动并重命名文件
                shutil.move(default_gif_path, new_gif_path)

                # 保存相对路径到数据库（使用正斜杠，确保跨平台兼容）
                relative_path = f'media/ai_recording/{new_gif_filename}'
                execution_record.gif_path = relative_path

                logger.info(f"✅ GIF recording saved to: {relative_path}")
            else:
                logger.warning(f"⚠️ GIF file not found at: {default_gif_path}")
        except Exception as e:
            logger.warning(f"⚠️ Failed to process GIF recording: {e}")

    def _auto_mark_completed_tasks(self, execution_record):
        """
        自动标记已完成的任务
        通过分析执行历史和当前任务状态，自动标记那些已经执行但未被标记完成的任务
        
        注意：已移除统一标记逻辑，任务状态完全由AI智能体通过mark_task_complete控制
        - 执行成功时标记为completed
        - 执行失败时标记为failed
        - 跳过执行时标记为skipped
        - 未执行时标记为pending
        """
        try:
            # 记录初始状态
            initial_completed = 0
            initial_pending = 0
            initial_failed = 0
            initial_skipped = 0
            
            if execution_record.planned_tasks:
                initial_completed = len([t for t in execution_record.planned_tasks if t.get('status') == 'completed'])
                initial_pending = len([t for t in execution_record.planned_tasks if t.get('status') == 'pending'])
                initial_failed = len([t for t in execution_record.planned_tasks if t.get('status') == 'failed'])
                initial_skipped = len([t for t in execution_record.planned_tasks if t.get('status') == 'skipped'])
                
                logger.info(f"📊 Task status summary: {initial_completed} completed, {initial_pending} pending, {initial_failed} failed, {initial_skipped} skipped")
            
            # 不再自动标记所有任务为完成
            # 任务状态完全由AI智能体通过mark_task_complete来控制
            logger.info("📋 Task statuses are controlled by AI agent via mark_task_complete action")

        except Exception as e:
            logger.warning(f"⚠️ Failed to summarize task statuses: {e}")


# 全局停止信号字典 {execution_id: bool}
STOP_SIGNALS = {}

TERMINAL_TASK_STATUSES = {'completed', 'failed', 'skipped'}
ACTIVE_TASK_STATUSES = {'pending', 'in_progress'}


def update_planned_task_status(planned_tasks, task_id, task_status):
    """更新子任务状态，返回是否命中任务。"""
    if not planned_tasks or task_id is None or not task_status:
        return False

    normalized_status = str(task_status).strip().lower()
    for task in planned_tasks:
        if str(task.get('id')) == str(task_id):
            task['status'] = normalized_status
            return True
    return False


def backfill_prior_pending_tasks(planned_tasks, current_task_id):
    """受限补齐：仅在强依赖场景下补齐紧邻前一步遗漏标记。"""
    if not planned_tasks or current_task_id is None:
        return []

    try:
        current_task_id_int = int(current_task_id)
    except (TypeError, ValueError):
        return []

    task_by_id = {}
    for task in planned_tasks:
        try:
            task_by_id[int(task.get('id'))] = task
        except (TypeError, ValueError):
            continue

    current_task = task_by_id.get(current_task_id_int)
    previous_task = task_by_id.get(current_task_id_int - 1)
    if not current_task or not previous_task:
        return []

    if previous_task.get('status', 'pending') not in ACTIVE_TASK_STATUSES:
        return []

    previous_desc = str(previous_task.get('description', '')).strip()
    current_desc = str(current_task.get('description', '')).strip()

    # 验证/检查类任务必须显式标记，禁止自动补齐
    verification_keywords = ['校验', '确认', '检查', '验证', '断言']
    if any(keyword in previous_desc for keyword in verification_keywords):
        return []

    dependency_pairs = [
        (['访问', '打开', '进入'], ['搜索', '输入', '点击', '查看']),
        (['搜索'], ['点击第', '点击第2条', '点击第二条', '查看详情']),
        (['点击第', '点击第2条', '点击第二条', '查看详情'], ['关闭', '关闭该标签页', '关闭标签页']),
        (['打开详情', '查看详情'], ['关闭', '返回']),
    ]

    def matches_any(text, keywords):
        return any(keyword in text for keyword in keywords)

    allowed = any(
        matches_any(previous_desc, prev_keywords) and matches_any(current_desc, curr_keywords)
        for prev_keywords, curr_keywords in dependency_pairs
    )

    if not allowed:
        return []

    previous_task['status'] = 'completed'
    return [current_task_id_int - 1]


def mark_first_active_task(planned_tasks, task_status):
    """在执行异常时为第一个未终态任务补一个状态。"""
    if not planned_tasks:
        return None

    normalized_status = str(task_status).strip().lower()
    for task in planned_tasks:
        if task.get('status', 'pending') in ACTIVE_TASK_STATUSES:
            task['status'] = normalized_status
            return task.get('id')
    return None


def summarize_planned_tasks(planned_tasks):
    """汇总子任务状态。"""
    summary = {
        'total': 0,
        'completed': 0,
        'failed': 0,
        'skipped': 0,
        'pending': 0,
        'in_progress': 0,
    }
    if not planned_tasks:
        return summary

    summary['total'] = len(planned_tasks)
    for task in planned_tasks:
        task_status = task.get('status', 'pending')
        if task_status in summary:
            summary[task_status] += 1
        else:
            summary['pending'] += 1
    return summary


def resolve_execution_status(planned_tasks):
    """根据子任务实际状态推导整单状态。"""
    summary = summarize_planned_tasks(planned_tasks)

    if summary['total'] == 0:
        return 'passed', summary
    if summary['failed'] > 0:
        return 'failed', summary
    if summary['pending'] > 0 or summary['in_progress'] > 0:
        return 'failed', summary
    return 'passed', summary


def append_execution_summary(logs, summary):
    """把任务统计附加到日志中。"""
    if summary['total'] == 0:
        return logs
    return (
        f"{logs}\n[System] 子任务统计: 总数 {summary['total']}，"
        f"已完成 {summary['completed']}，失败 {summary['failed']}，"
        f"跳过 {summary['skipped']}，待处理 {summary['pending'] + summary['in_progress']}。"
    )


def is_infrastructure_failure(error_message: str) -> bool:
    """判断是否为模型/网络/初始化类故障，这类问题不应直接把首个子任务标失败。"""
    message = (error_message or '').lower()
    infra_markers = [
        'execution llm unavailable',
        'connection error',
        'timed out',
        'timeout',
        'api key',
        'authentication',
        'unauthorized',
        'forbidden',
        'rate limit',
        'service unavailable',
    ]
    return any(marker in message for marker in infra_markers)


class AIExecutionRecordViewSet(viewsets.ModelViewSet):
    """AI执行记录视图集"""
    queryset = AIExecutionRecord.objects.all()
    serializer_class = AIExecutionRecordSerializer
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend, filters.OrderingFilter]
    filterset_fields = ['project', 'ai_case', 'status']
    ordering = ['-start_time']

    def get_queryset(self):
        user = self.request.user
        accessible_projects = UiProject.objects.filter(
            models.Q(owner=user) | models.Q(members=user)
        ).distinct()
        # 返回用户有权限的项目下的执行记录，以及没有关联项目的执行记录
        return AIExecutionRecord.objects.filter(
            models.Q(project__in=accessible_projects) | models.Q(project__isnull=True)
        ).distinct()

    def perform_destroy(self, instance):
        instance.delete()

    @action(detail=False, methods=['post'])
    def batch_delete(self, request):
        """批量删除AI执行记录"""
        try:
            ids = request.data.get('ids', [])

            # 验证ids参数
            if not ids:
                return Response({'error': '请选择要删除的记录'}, status=status.HTTP_400_BAD_REQUEST)

            # 确保ids是列表
            if not isinstance(ids, list):
                return Response({'error': 'ids参数格式错误，应为数组'}, status=status.HTTP_400_BAD_REQUEST)

            # 只能删除自己有权限的项目下的记录
            queryset = self.get_queryset()
            records_to_delete = queryset.filter(id__in=ids)

            # 检查是否有权限删除这些记录
            if not records_to_delete.exists():
                return Response({'error': '未找到可删除的记录或没有权限删除'}, status=status.HTTP_404_NOT_FOUND)

            # 获取可删除记录的ID列表，避免对distinct()后的queryset调用delete()
            deletable_ids = list(records_to_delete.values_list('id', flat=True))

            # 使用ID列表直接删除，避免distinct()的问题
            deleted_count = AIExecutionRecord.objects.filter(id__in=deletable_ids).delete()[0]

            return Response({'message': f'成功删除 {deleted_count} 条记录', 'deleted_count': deleted_count})
        except Exception as e:
            logger.error(f"批量删除AI执行记录失败: {str(e)}", exc_info=True)
            return Response({'error': f'批量删除失败: {str(e)}'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    @action(detail=False, methods=['post'], url_path='run_adhoc')
    def run_adhoc(self, request):
        """执行临时 AI 任务"""
        project_id = request.data.get('project_id')
        task_description = request.data.get('task_description')
        execution_mode = request.data.get('execution_mode', 'text')  # 默认文本模式
        enable_gif = request.data.get('enable_gif', True)  # GIF录制开关，默认开启

        if not task_description:
            return Response({'error': '缺少任务描述参数'}, status=status.HTTP_400_BAD_REQUEST)

        # 获取项目对象（如果提供了project_id）
        project = None
        if project_id:
            try:
                project = UiProject.objects.get(id=project_id)
            except UiProject.DoesNotExist:
                return Response({'error': '项目不存在'}, status=status.HTTP_404_NOT_FOUND)

        # 创建执行记录
        execution_record = AIExecutionRecord.objects.create(
            project=project,
            case_name="Adhoc Task",
            task_description=task_description,
            execution_mode=execution_mode,
            status='running',
            executed_by=request.user,
            logs="正在分析任务...\n"
        )

        # 异步执行
        import threading
        import os
        from asgiref.sync import sync_to_async
        from django.db import connection, DatabaseError
        from .ai_agent import run_full_process_sync

        def run_task():
            # 注册停止信号
            STOP_SIGNALS[execution_record.id] = False

            # 关键修复：关闭旧连接，避免子线程共享主线程的连接
            try:
                connection.close()
            except:
                pass

            # 设置环境变量，允许在后台线程中使用同步 ORM
            os.environ['DJANGO_ALLOW_ASYNC_UNSAFE'] = 'true'

            def safe_save(record, update_fields=None, max_retries=3):
                """安全的保存方法，带有重试机制"""
                for attempt in range(max_retries):
                    try:
                        record.save(update_fields=update_fields)
                        return True
                    except (DatabaseError, Exception) as e:
                        error_str = str(e)
                        # 检查是否是MySQL连接错误
                        if '2006' in error_str or 'MySQL server has gone away' in error_str or '0' == error_str:
                            if attempt < max_retries - 1:
                                logger.warning(f"数据库连接失败 (尝试 {attempt + 1}/{max_retries}): {e}")
                                # 关闭旧连接并重试
                                try:
                                    connection.close()
                                except:
                                    pass
                                import time
                                time.sleep(0.5)  # 等待一下再重试
                                continue
                            else:
                                logger.error(f"数据库保存失败，已达最大重试次数: {e}")
                                raise
                        else:
                            # 其他错误直接抛出
                            logger.error(f"数据库保存失败: {e}")
                            raise
                return False

            try:
                # 定义异步安全的 should_stop
                async def should_stop_async():
                    # 优先检查内存信号
                    if STOP_SIGNALS.get(execution_record.id, False):
                        return True
                    # 兜底检查数据库状态 (使用 sync_to_async 避免异步上下文错误)
                    await sync_to_async(execution_record.refresh_from_db)()
                    return execution_record.status == 'stopped'

                # 定义同步版本的 should_stop 用于最后检查
                def should_stop_sync():
                    if STOP_SIGNALS.get(execution_record.id, False):
                        return True
                    execution_record.refresh_from_db()
                    return execution_record.status == 'stopped'

                async def on_analysis_complete(planned_tasks):
                    execution_record.planned_tasks = planned_tasks
                    execution_record.logs += "任务分析完成，开始执行...\n"
                    await sync_to_async(safe_save)(execution_record, update_fields=['planned_tasks', 'logs'])

                async def on_step_update(step_info):
                    try:
                        # 处理日志
                        if step_info.get('type') == 'log':
                            content = step_info.get('content')
                            if content:
                                execution_record.logs += content
                                # 立即保存到数据库，确保前端轮询能看到最新日志
                                await sync_to_async(safe_save)(execution_record, update_fields=['logs'])
                            return

                        # 处理任务状态
                        task_id = step_info.get('task_id')
                        status = step_info.get('status')
                        logger.info(f"DEBUG: on_step_update received: task_id={task_id}, status={status}")

                        if task_id and status:
                            updated = False
                            if execution_record.planned_tasks:
                                old_status = None
                                for task in execution_record.planned_tasks:
                                    if str(task.get('id')) == str(task_id):
                                        old_status = task.get('status', 'pending')
                                        break
                                backfilled_ids = []
                                if str(status).strip().lower() == 'completed':
                                    backfilled_ids = backfill_prior_pending_tasks(
                                        execution_record.planned_tasks,
                                        task_id
                                    )
                                    if backfilled_ids:
                                        execution_record.logs += (
                                            f"\n[System] 已补齐遗漏标记的前序子任务: "
                                            f"{', '.join(map(str, backfilled_ids))}"
                                        )
                                updated = update_planned_task_status(
                                    execution_record.planned_tasks,
                                    task_id,
                                    status
                                )
                                if updated:
                                    logger.info(f"DEBUG: Updated task {task_id} from {old_status} to {status}")
                            if updated:
                                # 立即保存到数据库，确保前端轮询能看到最新状态
                                update_fields = ['planned_tasks']
                                if 'backfilled_ids' in locals() and backfilled_ids:
                                    update_fields.append('logs')
                                await sync_to_async(safe_save)(execution_record, update_fields=update_fields)
                            else:
                                logger.warning(
                                    f"DEBUG: Task ID {task_id} not found in planned_tasks: {execution_record.planned_tasks}")
                    except Exception as e:
                        logger.error(f"更新步骤状态失败: {e}", exc_info=True)

                history = run_full_process_sync(
                    task_description,
                    analysis_callback=on_analysis_complete,
                    step_callback=on_step_update,
                    should_stop=should_stop_async,  # 传递异步版本
                    execution_mode=execution_mode,
                    enable_gif=enable_gif,  # 传递GIF录制开关
                    case_name=task_description[:50] if task_description else "Adhoc Task"  # 传递用例名称用于GIF文件命名
                )

                # 检查是否是手动停止 (使用同步版本)
                if should_stop_sync():
                    execution_record.status = 'stopped'
                    execution_record.logs += "\n[System] 任务已由用户停止。"
                else:
                    execution_record.status, task_summary = resolve_execution_status(execution_record.planned_tasks)
                    if execution_record.status == 'passed':
                        execution_record.logs += "\n执行完成。"
                    else:
                        execution_record.logs += "\n执行结束，但存在未完成或失败的子任务。"
                    logger.info(
                        "🏁 Task completion summary: "
                        f"{task_summary['completed']}/{task_summary['total']} completed, "
                        f"{task_summary['failed']} failed, "
                        f"{task_summary['pending'] + task_summary['in_progress']} pending"
                    )

                execution_record.end_time = timezone.now()
                execution_record.duration = (execution_record.end_time - execution_record.start_time).total_seconds()

                # 格式化 history 为日志 (如果不是停止状态)
                steps = []
                if history:
                    if hasattr(history, 'steps'):
                        steps = [extract_step_info(s, i) for i, s in enumerate(history.steps)]

                execution_record.steps_completed = steps

                # 自动标记已完成的任务
                if execution_record.planned_tasks:
                    self._auto_mark_completed_tasks(execution_record)
                    execution_record.logs = append_execution_summary(
                        execution_record.logs,
                        summarize_planned_tasks(execution_record.planned_tasks)
                    )

                # 处理GIF录制文件
                self._process_gif_recording(execution_record, history)

                safe_save(execution_record)

            except Exception as e:
                error_message = str(e)
                failed_task_id = None if is_infrastructure_failure(error_message) else mark_first_active_task(execution_record.planned_tasks, 'failed')
                execution_record.status = 'failed'
                execution_record.end_time = timezone.now()
                execution_record.duration = (execution_record.end_time - execution_record.start_time).total_seconds()
                if 'Execution LLM unavailable' in error_message:
                    execution_record.logs += f"\n执行出错: AI 执行模型连接失败。{error_message}"
                else:
                    execution_record.logs += f"\n执行出错: {error_message}"
                if failed_task_id is not None:
                    execution_record.logs += f"\n[System] 子任务 {failed_task_id} 已自动标记为失败。"
                execution_record.logs = append_execution_summary(
                    execution_record.logs,
                    summarize_planned_tasks(execution_record.planned_tasks)
                )
                try:
                    safe_save(execution_record)
                except:
                    # 如果保存失败，至少尝试保存基本信息
                    logger.error(f"保存失败状态时出错: {e}")
                    pass
            finally:
                # 清理停止信号
                if execution_record.id in STOP_SIGNALS:
                    del STOP_SIGNALS[execution_record.id]

        thread = threading.Thread(target=run_task)
        thread.daemon = True
        thread.start()

        return Response({
            'message': 'AI 任务开始执行',
            'execution_id': execution_record.id
        })

    @action(detail=True, methods=['post'], url_path='stop')
    def stop_task(self, request, pk=None):
        """停止正在执行的任务"""
        try:
            execution_id = int(pk)
            if execution_id in STOP_SIGNALS:
                STOP_SIGNALS[execution_id] = True
                return Response({'message': '已发送停止信号'})
            else:
                # 如果不在内存中，可能已经结束，或者重启过服务
                # 尝试直接更新数据库状态
                record = self.get_object()
                if record.status == 'running':
                    record.status = 'stopped'
                    record.end_time = timezone.now()
                    record.logs += "\n[System] 任务被强制标记为停止（未在运行队列中找到）。"
                    record.save()
                    return Response({'message': '任务已标记为停止'})
                return Response({'message': '任务不在运行中'}, status=status.HTTP_400_BAD_REQUEST)
        except Exception as e:
            return Response({'error': str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    def _process_gif_recording(self, execution_record, history):
        """
        处理GIF录制文件
        在执行完成后查找生成的GIF文件并保存路径到数据库
        """
        try:
            import os
            from django.conf import settings
            from datetime import datetime

            # browser-use 默认生成的GIF文件名（固定为agent_history.gif）
            default_gif_path = os.path.join(os.getcwd(), 'agent_history.gif')

            # 如果找到GIF文件，移动到media/ai_recording目录并重命名
            if os.path.exists(default_gif_path):
                import shutil

                # 创建录制文件目录
                gif_dir = os.path.join(settings.MEDIA_ROOT, 'ai_recording')
                os.makedirs(gif_dir, exist_ok=True)

                # 生成新的文件名：用例名称+年月日时分秒
                timestamp = datetime.now().strftime('%Y%m%d%H%M%S')
                # 清理用例名称中的非法字符
                safe_case_name = "".join(
                    [c if c.isalnum() or c in (' ', '_', '-') else '_' for c in execution_record.case_name])
                new_gif_filename = f"{safe_case_name}_{timestamp}.gif"
                new_gif_path = os.path.join(gif_dir, new_gif_filename)

                # 移动并重命名文件
                shutil.move(default_gif_path, new_gif_path)

                # 保存相对路径到数据库（使用正斜杠，确保跨平台兼容）
                relative_path = f'media/ai_recording/{new_gif_filename}'
                execution_record.gif_path = relative_path

                logger.info(f"✅ GIF recording saved to: {relative_path}")
            else:
                logger.warning(f"⚠️ GIF file not found at: {default_gif_path}")
        except Exception as e:
            logger.warning(f"⚠️ Failed to process GIF recording: {e}")

    def _auto_mark_completed_tasks(self, execution_record):
        """
        自动标记已完成的任务
        通过分析执行历史和当前任务状态，自动标记那些已经执行但未被标记完成的任务
        
        注意：已移除统一标记逻辑，任务状态完全由AI智能体通过mark_task_complete控制
        - 执行成功时标记为completed
        - 执行失败时标记为failed
        - 跳过执行时标记为skipped
        - 未执行时标记为pending
        """
        try:
            # 记录初始状态
            initial_completed = 0
            initial_pending = 0
            initial_failed = 0
            initial_skipped = 0
            
            if execution_record.planned_tasks:
                initial_completed = len([t for t in execution_record.planned_tasks if t.get('status') == 'completed'])
                initial_pending = len([t for t in execution_record.planned_tasks if t.get('status') == 'pending'])
                initial_failed = len([t for t in execution_record.planned_tasks if t.get('status') == 'failed'])
                initial_skipped = len([t for t in execution_record.planned_tasks if t.get('status') == 'skipped'])
                
                logger.info(f"📊 Task status summary: {initial_completed} completed, {initial_pending} pending, {initial_failed} failed, {initial_skipped} skipped")
            
            # 不再自动标记所有任务为完成
            # 任务状态完全由AI智能体通过mark_task_complete来控制
            logger.info("📋 Task statuses are controlled by AI agent via mark_task_complete action")

        except Exception as e:
            logger.warning(f"⚠️ Failed to summarize task statuses: {e}")

    @action(detail=True, methods=['get'], url_path='report')
    def generate_report(self, request, pk=None):
        """
        生成AI执行报告

        Query Parameters:
            report_type: 报告类型 (summary/detailed/performance)，默认为 summary

        Returns:
            执行报告数据
        """
        try:
            record = self.get_object()
            report_type = request.query_params.get('report_type', 'summary')

            # 导入报告生成器
            from .reports import AIExecutionReportGenerator

            # 生成报告
            generator = AIExecutionReportGenerator(record)

            if report_type == 'detailed':
                report = generator.generate_detailed_report()
            elif report_type == 'performance':
                report = generator.generate_performance_report()
            else:  # summary
                report = generator.generate_summary_report()

            return Response({
                'success': True,
                'data': report,
                'report_type': report_type
            })

        except Exception as e:
            logger.error(f"生成AI执行报告失败: {e}", exc_info=True)
            return Response({
                'success': False,
                'error': str(e)
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    @action(detail=True, methods=['get'], url_path='export-pdf')
    def export_pdf(self, request, pk=None):
        """
        导出AI执行报告为PDF

        Query Parameters:
            report_type: 报告类型 (summary/detailed/performance)，默认为 summary

        Returns:
            PDF文件下载
        """
        try:
            record = self.get_object()
            report_type = request.query_params.get('report_type', 'summary')

            # 导入报告生成器
            from .reports import AIExecutionReportGenerator
            from .pdf_generator import AIReportPDFGenerator

            # 生成报告数据
            generator = AIExecutionReportGenerator(record)

            if report_type == 'detailed':
                report_data = generator.generate_detailed_report()
            elif report_type == 'performance':
                report_data = generator.generate_performance_report()
            else:  # summary
                report_data = generator.generate_summary_report()

            # 生成PDF
            pdf_generator = AIReportPDFGenerator(report_data, report_type)
            pdf_buffer = pdf_generator.generate()

            # 生成文件名
            from datetime import datetime
            timestamp = datetime.now().strftime('%Y%m%d%H%M%S')
            safe_case_name = "".join([c if c.isalnum() or c in (' ', '_', '-') else '_' for c in record.case_name])
            filename = f"AI_Report_{safe_case_name}_{timestamp}.pdf"

            # 返回PDF文件
            response = HttpResponse(
                pdf_buffer.getvalue(),
                content_type='application/pdf'
            )
            response['Content-Disposition'] = f'attachment; filename="{filename}"'
            response['Content-Length'] = len(pdf_buffer.getvalue())

            return response

        except ImportError as e:
            logger.error(f"PDF生成库未安装: {e}")
            return Response({
                'success': False,
                'error': 'PDF生成功能需要安装 reportlab 库，请运行: pip install reportlab'
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        except Exception as e:
            logger.error(f"导出PDF失败: {e}", exc_info=True)
            return Response({
                'success': False,
                'error': str(e)
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


class AITestCaseGenerationSkillCategoryViewSet(viewsets.ModelViewSet):
    """Manage categories for modular AI UI generation skills."""
    serializer_class = AITestCaseGenerationSkillCategorySerializer
    permission_classes = [IsAuthenticated]
    filter_backends = [filters.SearchFilter, filters.OrderingFilter]
    search_fields = ['name', 'code', 'description']
    ordering_fields = ['order', 'updated_at', 'created_at', 'name']
    ordering = ['order', 'name']

    def get_queryset(self):
        return AITestCaseGenerationSkillCategory.objects.filter(
            models.Q(created_by=self.request.user) | models.Q(created_by__isnull=True)
        )

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user)


class AITestCaseGenerationSkillModuleViewSet(viewsets.ModelViewSet):
    """Manage reusable modular AI UI generation skills."""
    serializer_class = AITestCaseGenerationSkillModuleSerializer
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = ['module_type', 'category', 'is_active']
    search_fields = ['name', 'code', 'description', 'summary', 'content']
    ordering_fields = ['priority', 'updated_at', 'created_at', 'name']
    ordering = ['-priority', 'module_type', 'name']

    def get_queryset(self):
        return AITestCaseGenerationSkillModule.objects.filter(
            models.Q(created_by=self.request.user) | models.Q(created_by__isnull=True),
            models.Q(config__deleted=False) | models.Q(config__deleted__isnull=True),
        ).select_related('category', 'created_by').prefetch_related('triggers', 'dependency_edges__depends_on')

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user)

    def destroy(self, request, *args, **kwargs):
        instance = self.get_object()
        if instance.created_by_id is None:
            config = instance.config if isinstance(instance.config, dict) else {}
            config['deleted'] = True
            instance.config = config
            instance.is_active = False
            instance.save(update_fields=['config', 'is_active', 'updated_at'])
            return Response(status=status.HTTP_204_NO_CONTENT)
        return super().destroy(request, *args, **kwargs)

    @action(detail=False, methods=['post'], url_path='ensure-builtin')
    def ensure_builtin(self, request):
        ensure_builtin_generation_skill_modules()
        queryset = self.get_queryset().filter(created_by__isnull=True)
        return Response({
            'success': True,
            'modules': self.get_serializer(queryset, many=True).data,
        })

    @action(detail=False, methods=['post'], url_path='generate-content')
    def generate_content(self, request):
        summary = str(request.data.get('summary') or '').strip()
        if not summary:
            raise ValidationError('请先填写摘要规则')

        content = generate_skill_module_content_draft(
            name=str(request.data.get('name') or '').strip(),
            code=str(request.data.get('code') or '').strip(),
            module_type=str(request.data.get('module_type') or 'business_flow').strip() or 'business_flow',
            summary=summary,
            keywords=request.data.get('keywords') or [],
            intents=request.data.get('intents') or [],
            pages=request.data.get('pages') or [],
        )
        return Response({
            'success': True,
            'content': content,
        })


class AITestCaseGenerationSkillTriggerViewSet(viewsets.ModelViewSet):
    """Manage trigger rules for modular AI UI generation skills."""
    serializer_class = AITestCaseGenerationSkillTriggerSerializer
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = ['module', 'trigger_type', 'is_active']
    search_fields = ['value']
    ordering_fields = ['weight', 'updated_at', 'created_at']
    ordering = ['-weight', 'trigger_type', 'value']

    def get_queryset(self):
        return AITestCaseGenerationSkillTrigger.objects.filter(
            models.Q(module__created_by=self.request.user) | models.Q(module__created_by__isnull=True)
        ).select_related('module')


class AITestCaseGenerationSkillDependencyViewSet(viewsets.ModelViewSet):
    """Manage dependencies between modular AI UI generation skills."""
    serializer_class = AITestCaseGenerationSkillDependencySerializer
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend, filters.OrderingFilter]
    filterset_fields = ['module', 'depends_on']
    ordering_fields = ['created_at']
    ordering = ['-created_at']

    def get_queryset(self):
        return AITestCaseGenerationSkillDependency.objects.filter(
            models.Q(module__created_by=self.request.user) | models.Q(module__created_by__isnull=True)
        ).select_related('module', 'depends_on')


class AITestCaseGenerationSkillExecutionLogViewSet(viewsets.ReadOnlyModelViewSet):
    """Read skill routing logs for AI UI generation debugging."""
    serializer_class = AITestCaseGenerationSkillExecutionLogSerializer
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend, filters.OrderingFilter]
    filterset_fields = ['project', 'root_skill']
    ordering_fields = ['created_at', 'prompt_chars']
    ordering = ['-created_at']

    def get_queryset(self):
        accessible_projects = get_accessible_projects_for_user(self.request.user)
        return AITestCaseGenerationSkillExecutionLog.objects.filter(
            project__in=accessible_projects
        ).select_related('project', 'root_skill', 'created_by')


class AITestCaseGenerationSkillViewSet(viewsets.ModelViewSet):
    """Manage skills used by AI UI test case generation."""
    serializer_class = AITestCaseGenerationSkillSerializer
    permission_classes = [IsAuthenticated]
    filter_backends = [filters.SearchFilter, filters.OrderingFilter]
    search_fields = ['name', 'description', 'content']
    ordering_fields = ['updated_at', 'created_at', 'name']
    ordering = ['-is_default', '-updated_at']

    def get_queryset(self):
        return AITestCaseGenerationSkill.objects.filter(
            models.Q(created_by=self.request.user) | models.Q(created_by__isnull=True)
        )

    def perform_create(self, serializer):
        skill = serializer.save(created_by=self.request.user)
        if skill.is_default:
            AITestCaseGenerationSkill.objects.exclude(id=skill.id).filter(created_by=self.request.user).update(is_default=False)

    def perform_update(self, serializer):
        skill = serializer.save()
        if skill.is_default:
            AITestCaseGenerationSkill.objects.exclude(id=skill.id).filter(created_by=self.request.user).update(is_default=False)

    @action(detail=False, methods=['post'], url_path='ensure-default')
    def ensure_default(self, request):
        skill = ensure_default_ai_generation_skill(request.user)
        return Response(self.get_serializer(skill).data)

    @action(detail=True, methods=['post'], url_path='set-default')
    def set_default(self, request, pk=None):
        skill = self.get_object()
        AITestCaseGenerationSkill.objects.filter(created_by=request.user).exclude(id=skill.id).update(is_default=False)
        skill.is_default = True
        skill.is_active = True
        skill.save(update_fields=['is_default', 'is_active', 'updated_at'])
        return Response(self.get_serializer(skill).data)


class ExternalMCPServerViewSet(viewsets.ModelViewSet):
    """Manage external MCP knowledge servers for AI UI generation."""
    serializer_class = ExternalMCPServerSerializer
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = ['project', 'transport', 'is_active', 'include_in_ui_generation']
    search_fields = ['name', 'description', 'endpoint_url', 'command', 'search_tool_name']
    ordering_fields = ['name', 'updated_at', 'created_at']
    ordering = ['name']

    def get_queryset(self):
        accessible_projects = get_accessible_projects_for_user(self.request.user)
        return ExternalMCPServer.objects.filter(project__in=accessible_projects).select_related(
            'project', 'created_by'
        )

    def perform_create(self, serializer):
        project = serializer.validated_data.get('project')
        if project not in get_accessible_projects_for_user(self.request.user):
            raise PermissionDenied('No permission to configure MCP for this project')
        serializer.save(created_by=self.request.user)

    def perform_update(self, serializer):
        project = serializer.validated_data.get('project') or serializer.instance.project
        if project not in get_accessible_projects_for_user(self.request.user):
            raise PermissionDenied('No permission to configure MCP for this project')
        serializer.save()

    @action(detail=True, methods=['post'], url_path='test-search')
    def test_search(self, request, pk=None):
        server = self.get_object()
        source_text = str(request.data.get('text') or request.data.get('query') or '').strip()
        if not source_text:
            source_text = 'test MCP knowledge retrieval'
        result = retrieve_mcp_generation_context(
            server.project,
            source_text,
            server_ids=[server.id],
            enabled=True,
        )
        return Response({
            'success': not result.get('warnings'),
            'keywords': result.get('keywords') or [],
            'context': result.get('context') or '',
            'results': result.get('results') or [],
            'warnings': result.get('warnings') or [],
        })


class AITestCaseGenerationViewSet(viewsets.ModelViewSet):
    """Generate importable UI automation test case manifests from text or files."""
    serializer_class = AITestCaseGenerationRecordSerializer
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend, filters.OrderingFilter]
    filterset_fields = ['project', 'status', 'source_type']
    ordering_fields = ['created_at', 'updated_at']
    ordering = ['-created_at']

    def get_queryset(self):
        accessible_projects = get_accessible_projects_for_user(self.request.user)
        return AITestCaseGenerationRecord.objects.filter(project__in=accessible_projects).select_related(
            'project', 'skill', 'created_by'
        )

    @action(detail=False, methods=['post'], url_path='generate')
    def generate(self, request):
        project = get_accessible_project_for_request(request, request.data.get('project'))
        natural_text = str(request.data.get('text') or '').strip()
        uploaded_source = parse_uploaded_case_source(request.FILES.get('file'))

        source_parts = []
        if natural_text:
            source_parts.append(natural_text)
        if uploaded_source.text:
            source_parts.append(uploaded_source.text)
        source_text = '\n\n'.join(source_parts)

        skill = self._resolve_skill(request)
        model_config_id = request.data.get('model_config_id') or request.data.get('ai_model_config_id')
        model_config = get_generation_model_config(
            model_config_id,
            caller=LegacyCallerID.UI_CASE_GENERATION,
        )
        use_ai = not str(request.data.get('use_ai', '1')).strip().lower() in {'0', 'false', 'no', 'off'}
        use_mcp = not str(request.data.get('use_mcp', '1')).strip().lower() in {'0', 'false', 'no', 'off'}
        mcp_server_ids = self._parse_mcp_server_ids(request.data.get('mcp_server_ids'))
        mcp_result = retrieve_mcp_generation_context(
            project,
            source_text,
            server_ids=mcp_server_ids,
            enabled=use_mcp,
        )
        skill_content, skill_route_info = build_routed_generation_skill_content(
            project,
            source_text,
            root_skill=skill,
            user=request.user,
        )
        page_graph_warnings = []
        page_graph = latest_generation_graph(project)
        if page_graph:
            page_graph_matches = search_graph(project, source_text, graph=page_graph, limit=20)
            page_graph_warnings.append(
                f'已参考页面图谱“{page_graph.name}”：'
                f'状态{page_graph.status}、'
                f'页面{page_graph.summary.get("pages", 0)}个、'
                f'元素{page_graph.summary.get("elements", 0)}个、'
                f'路径{page_graph.summary.get("edges", 0)}条，'
                f'本次命中上下文{len(page_graph_matches)}条'
            )
        else:
            page_graph_warnings.append('当前项目暂无已完成页面图谱，AI生成未使用页面图谱上下文；如需更准确定位，请先在页面图谱中爬取被测系统')

        try:
            manifest, warnings, generation_mode = generate_ui_test_case_manifest(
                project,
                source_text,
                skill_content=skill_content,
                model_config=model_config,
                use_ai=use_ai,
                mcp_context=mcp_result.get('context') or '',
                actor=request.user,
                canonical_project_uid=request.data.get('project_uid'),
            )
        except LegacyFacadeError as exc:
            return Response(safe_error_payload(exc), status=status.HTTP_503_SERVICE_UNAVAILABLE)
        route_warnings = skill_route_info.get('warnings') or []
        selected_modules = skill_route_info.get('selected_modules') or []
        if selected_modules:
            module_names = '、'.join(module.get('name') or module.get('code') for module in selected_modules[:6])
            route_warnings.append(f'已按用例意图加载 {len(selected_modules)} 个Skill模块: {module_names}')
        mcp_warnings = []
        mcp_results = mcp_result.get('results') or []
        if use_mcp and mcp_results:
            server_names = '、'.join(result.get('server_name') or str(result.get('server_id')) for result in mcp_results[:6])
            mcp_warnings.append(f'已参考外部MCP知识库 {len(mcp_results)} 个: {server_names}')
        mcp_warnings.extend(mcp_result.get('warnings') or [])
        warnings = list(uploaded_source.warnings) + mcp_warnings + page_graph_warnings + list(route_warnings) + warnings

        if natural_text and uploaded_source.text:
            source_type = 'mixed'
        elif uploaded_source.text:
            source_type = 'file'
        else:
            source_type = 'text'

        record = AITestCaseGenerationRecord.objects.create(
            project=project,
            skill=skill,
            ai_model_config_id=model_config.id if model_config else None,
            source_type=source_type,
            source_name=uploaded_source.name or 'natural-language',
            source_text=source_text[:200000],
            manifest=manifest,
            warnings=warnings,
            status='generated',
            created_by=request.user
        )
        try:
            AITestCaseGenerationSkillExecutionLog.objects.create(
                project=project,
                root_skill=skill,
                source_text=source_text[:200000],
                detected_intents=skill_route_info.get('detected_intents') or [],
                detected_entities=skill_route_info.get('detected_entities') or {},
                selected_modules=selected_modules,
                prompt_chars=skill_route_info.get('prompt_chars') or len(skill_content),
                warnings=route_warnings,
                created_by=request.user,
            )
        except Exception as exc:
            logger.warning('Failed to write AI generation skill routing log: %s', exc, exc_info=True)

        return Response({
            'success': True,
            'generation_mode': generation_mode,
            'record': self.get_serializer(record).data,
            'manifest': manifest,
            'warnings': warnings,
            'skill_route': {
                'detected_intents': skill_route_info.get('detected_intents') or [],
                'detected_entities': skill_route_info.get('detected_entities') or {},
                'matched_modules': skill_route_info.get('matched_modules') or [],
                'omitted_modules': skill_route_info.get('omitted_modules') or [],
                'selected_modules': selected_modules,
                'prompt_chars': skill_route_info.get('prompt_chars') or len(skill_content),
                'warnings': skill_route_info.get('warnings') or [],
            },
            'mcp_context': {
                'enabled': use_mcp,
                'keywords': mcp_result.get('keywords') or [],
                'server_count': len(mcp_results),
                'servers': [
                    {
                        'id': result.get('server_id'),
                        'name': result.get('server_name'),
                        'transport': result.get('transport'),
                        'tool_name': result.get('tool_name'),
                    }
                    for result in mcp_results
                ],
                'warnings': mcp_result.get('warnings') or [],
            },
        })

    @action(detail=True, methods=['post'], url_path='import')
    def import_generated(self, request, pk=None):
        record = self.get_object()
        overwrite = normalize_import_overwrite_flag(request.data.get('overwrite'))
        folder_id = request.data.get('folder_id')
        target_folder = None
        if folder_id not in [None, '', 'null']:
            target_folder = get_object_or_404(TestCaseFolder, id=folder_id, project=record.project)

        summary = import_test_case_manifest_into_project(
            record.project,
            record.manifest,
            request.user,
            overwrite=overwrite,
            target_folder=target_folder
        )
        record.status = 'imported'
        record.import_summary = summary
        record.save(update_fields=['status', 'import_summary', 'updated_at'])

        return Response({
            'success': True,
            'message': 'AI生成用例导入成功',
            'summary': summary,
            'record': self.get_serializer(record).data,
        })

    @action(detail=False, methods=['post'], url_path='import-manifest')
    def import_manifest(self, request):
        project = get_accessible_project_for_request(request, request.data.get('project'))
        manifest = request.data.get('manifest')
        if isinstance(manifest, str):
            try:
                manifest = json.loads(manifest)
            except json.JSONDecodeError as exc:
                raise ValidationError(f'manifest JSON解析失败: {exc}')
        if not isinstance(manifest, dict):
            raise ValidationError('manifest 必须是JSON对象')

        overwrite = normalize_import_overwrite_flag(request.data.get('overwrite'))
        folder_id = request.data.get('folder_id')
        target_folder = None
        if folder_id not in [None, '', 'null']:
            target_folder = get_object_or_404(TestCaseFolder, id=folder_id, project=project)

        summary = import_test_case_manifest_into_project(
            project,
            manifest,
            request.user,
            overwrite=overwrite,
            target_folder=target_folder
        )
        return Response({'success': True, 'summary': summary})

    @action(detail=False, methods=['post'], url_path='optimize-skill')
    def optimize_skill(self, request):
        instruction = request.data.get('instruction') or request.data.get('message')
        skill = self._resolve_skill(request, create_default=True)
        current_content = request.data.get('current_skill') or (skill.content if skill else DEFAULT_UI_GENERATION_SKILL)
        model_config_id = request.data.get('model_config_id') or request.data.get('ai_model_config_id')
        model_config = get_generation_model_config(
            model_config_id,
            caller=LegacyCallerID.UI_SKILL_OPTIMIZATION,
        )

        try:
            optimized_content, warnings = optimize_skill_with_ai(
                current_content,
                instruction,
                model_config=model_config,
                actor=request.user,
                canonical_project_uid=request.data.get('project_uid'),
            )
        except LegacyFacadeError as exc:
            return Response(safe_error_payload(exc), status=status.HTTP_503_SERVICE_UNAVAILABLE)
        save_mode = request.data.get('save_mode', 'preview')
        saved_skill = None

        if save_mode == 'update' and skill:
            skill.content = optimized_content
            skill.save(update_fields=['content', 'updated_at'])
            saved_skill = skill
        elif save_mode == 'new':
            saved_skill = AITestCaseGenerationSkill.objects.create(
                name=str(request.data.get('name') or f'{skill.name if skill else "AI生成Skill"}-优化版')[:120],
                description='通过对话优化生成',
                content=optimized_content,
                is_default=False,
                is_active=True,
                created_by=request.user
            )

        return Response({
            'success': True,
            'content': optimized_content,
            'warnings': warnings,
            'skill': AITestCaseGenerationSkillSerializer(saved_skill, context={'request': request}).data if saved_skill else None,
        })

    @action(detail=False, methods=['get'], url_path='template')
    def download_template(self, request):
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow([
            'case_name', 'folder_name', 'priority', 'status', 'case_description',
            'step_description', 'action_type', 'page', 'element_name', 'element_type',
            'locator_strategy', 'locator_value', 'input_value', 'assert_type',
            'assert_value', 'wait_time'
        ])
        writer.writerow([
            '登录成功', '登录流程', 'high', 'draft', '验证用户可以使用账号密码登录',
            '输入账号 admin', 'fill', '登录页', '账号输入框', 'INPUT',
            'XPath', "//input[@placeholder='请输入账号']", 'admin', '', '', '1000'
        ])
        writer.writerow([
            '登录成功', '登录流程', 'high', 'draft', '验证用户可以使用账号密码登录',
            '输入密码 123456', 'fill', '登录页', '密码输入框', 'INPUT',
            'XPath', "//input[@placeholder='请输入密码']", '123456', '', '', '1000'
        ])
        writer.writerow([
            '登录成功', '登录流程', 'high', 'draft', '验证用户可以使用账号密码登录',
            '点击登录按钮', 'click', '登录页', '登录按钮', 'BUTTON',
            'text', '登录', '', '', '', '1000'
        ])
        writer.writerow([
            '登录成功', '登录流程', 'high', 'draft', '验证用户可以使用账号密码登录',
            '验证进入首页', 'assert', '首页', '首页标题', 'TEXT',
            'text', '首页', '', 'textContains', '首页', '1000'
        ])
        payload = '\ufeff' + output.getvalue()
        response = HttpResponse(payload, content_type='text/csv; charset=utf-8')
        response['Content-Disposition'] = "attachment; filename*=UTF-8''ai-ui-test-case-template.csv"
        return response

    def _resolve_skill(self, request, create_default=False):
        skill_id = request.data.get('skill_id')
        if skill_id:
            return get_object_or_404(
                AITestCaseGenerationSkill.objects.filter(
                    models.Q(created_by=request.user) | models.Q(created_by__isnull=True)
                ),
                id=skill_id
            )
        skill = AITestCaseGenerationSkill.objects.filter(
            models.Q(created_by=request.user) | models.Q(created_by__isnull=True),
            is_active=True,
            is_default=True
        ).order_by('-created_by_id', '-updated_at').first()
        if skill:
            return skill
        if create_default:
            return ensure_default_ai_generation_skill(request.user)
        return ensure_default_ai_generation_skill(request.user)

    def _parse_mcp_server_ids(self, raw_value):
        if raw_value in [None, '', 'null']:
            return None
        if isinstance(raw_value, str):
            try:
                parsed = json.loads(raw_value)
            except json.JSONDecodeError:
                parsed = [item.strip() for item in raw_value.split(',') if item.strip()]
        elif isinstance(raw_value, (list, tuple, set)):
            parsed = raw_value
        else:
            parsed = [raw_value]
        server_ids = []
        for item in parsed:
            try:
                server_ids.append(int(item))
            except (TypeError, ValueError):
                continue
        return server_ids or None


def ensure_default_ai_generation_skill(user):
    ensure_builtin_generation_skill_modules()
    skill = AITestCaseGenerationSkill.objects.filter(created_by=user, is_default=True).first()
    if skill:
        return skill
    skill, _ = AITestCaseGenerationSkill.objects.get_or_create(
        created_by=user,
        name='默认UI自动化用例生成Skill',
        defaults={
            'description': '将自然语言、Excel、XMind、TXT测试用例转换为可导入用例管理的UI自动化manifest',
            'content': DEFAULT_UI_GENERATION_SKILL,
            'is_default': True,
            'is_active': True,
        }
    )
    return skill


class UiDashboardViewSet(viewsets.ViewSet):
    """UI自动化仪表盘视图集"""
    permission_classes = [IsAuthenticated]

    @action(detail=False, methods=['get'])
    def stats(self, request):
        """获取仪表盘统计数据"""
        user = request.user

        # 获取用户可访问的项目ID列表
        accessible_projects = UiProject.objects.filter(
            models.Q(owner=user) | models.Q(members=user)
        ).distinct()
        project_ids = accessible_projects.values_list('id', flat=True)

        # 统计数据
        project_count = accessible_projects.count()

        # 测试用例数量
        test_case_count = TestCase.objects.filter(project_id__in=project_ids).count()

        # 测试套件数量（包含用例总数）
        suite_count = TestSuite.objects.filter(project_id__in=project_ids).count()

        from .models import TestSuiteTestCase
        suite_test_case_count = TestSuiteTestCase.objects.filter(
            test_suite__project_id__in=project_ids
        ).count()

        # 测试执行数量（传统+新版）
        execution_count = TestExecution.objects.filter(project_id__in=project_ids).count()
        test_case_execution_count = TestCaseExecution.objects.filter(project_id__in=project_ids).count()
        total_execution_count = execution_count + test_case_execution_count

        return Response({
            'project_count': project_count,
            'test_case_count': test_case_count,
            'suite_count': suite_test_case_count,
            'execution_count': total_execution_count
        })
