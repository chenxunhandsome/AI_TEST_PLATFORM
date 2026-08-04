import hashlib
import json
import logging
import os
import re
from collections import Counter, defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4
from urllib.parse import parse_qsl, unquote, urldefrag, urljoin, urlparse

from bs4 import BeautifulSoup
from django.db import close_old_connections, models, transaction
from django.utils import timezone
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright

from .locator_strategy_defaults import ensure_default_locator_strategies
from .models import (
    Element,
    ElementGroup,
    LocatorStrategy,
    UIPageEdge,
    UIPageElement,
    UIPageGraph,
    UIPageNode,
    UiProject,
)

logger = logging.getLogger(__name__)

PAGE_GRAPH_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix='page-graph-crawl')
PAGE_GRAPH_STALE_RUNNING_MINUTES = 30
PAGE_GRAPH_PROCESS_STARTED_AT = timezone.now()
PAGE_GRAPH_RESTART_GRACE_SECONDS = 10
PAGE_GRAPH_LOGIN_HEARTBEAT_SECONDS = 5
PAGE_GRAPH_LOGIN_STALE_SECONDS = 120
PAGE_GRAPH_LOGIN_MAX_TIMEOUT_SECONDS = 180
PAGE_GRAPH_MAX_STORED_PENDING_SNAPSHOTS = 200
PAGE_GRAPH_DEFAULT_ACTION_BLACKLIST_KEYWORDS = (
    '\u5e2e\u52a9',
    '\u767e\u5ea6',
    '\u767e\u5ea6\u9996\u9875',
    '\u5173\u4e8e\u767e\u5ea6',
    '\u5730\u56fe',
    '\u8d44\u8baf',
    '\u65b0\u95fb',
    '\u89c6\u9891',
    '\u767e\u79d1',
    '\u6587\u5e93',
    '\u8d34\u5427',
    '\u7ffb\u8bd1',
    'baidu',
    'hao123',
    'about baidu',
)
PAGE_GRAPH_DEFAULT_BLOCKED_ROUTE_PATTERNS = (
    'baidu',
    'hao123',
    'help',
)

INTERACTIVE_SELECTOR = (
    'a[href], button, input, textarea, select, [role="button"], [role="link"], '
    '[role="menuitem"], [role="tab"], [role="option"], [onclick], [data-testid], '
    '[data-test], [aria-label], [tabindex], '
    '[class*="workspace" i], [class*="module" i], [class*="card" i], '
    '[class*="menu" i], [class*="nav" i], [class*="tile" i], [class*="entry" i]'
)

DANGEROUS_TEXT_RE = re.compile(
    r'(删除|移除|注销|退出|登出|清空|重置|提交|保存|确定|确认|禁用|启用|delete|remove|logout|submit|save|confirm|reset)',
    re.I,
)
NAVIGATION_TEXT_RE = re.compile(
    r'(首页|主页|管理|列表|中心|设置|配置|查询|搜索|报表|统计|页面|菜单|详情|工作台|dashboard|home|list|manage|setting|config|report|search)',
    re.I,
)

FUNCTION_ENTRY_TEXT_RE = re.compile(
    r'(工作区|自动化|测试|管理|中心|列表|配置|设置|查询|搜索|报表|统计|菜单|模块|应用|'
    r'新增|新建|创建|导入|导出|发布|公告|业务流程|数据集|动态数据集|'
    r'workspace|automation|test|manage|setting|config|report|search|module|app|menu|'
    r'create|new|add|import|export|publish|dataset|workflow)',
    re.I,
)
RECORD_ACTION_TEXT_RE = re.compile(
    r'^(查看|详情|编辑|修改|处理|办理|审批|打开|进入|更多|detail|view|edit|modify|process|handle|approve|open|enter|more)$',
    re.I,
)
DATA_ROUTE_PARAM_RE = re.compile(
    r'(^|[?&#/])(id|uuid|guid|recordId|record_id|businessId|business_id|processId|process_id|instanceId|instance_id|dataId|data_id)=',
    re.I,
)
DATA_ROUTE_VALUE_RE = re.compile(
    r'([?&#/=-])([0-9]{6,}|[a-f0-9]{16,}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})(?=[$&#/?]|$)',
    re.I,
)

DYNAMIC_TOKEN_RE = re.compile(
    r'(^\d+$|[0-9]{6,}|[a-f0-9]{8,}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|'
    r'\b\d{10,13}\b|^[A-Za-z0-9_-]{12,}$)',
    re.I,
)
VOLATILE_CLASS_RE = re.compile(r'(active|selected|disabled|hover|focus|open|show|hide|enter|leave|transition|loading)', re.I)
STRUCTURAL_LOCATOR_RE = re.compile(r'(:nth-of-type\(|/\w+\[\d+\]|^\s*//(?:\w+\[\d+\]/?)+\s*$)', re.I)

DANGEROUS_TEXT_RE = re.compile(
    r'(删除|移除|注销|退出|登出|清空|重置|提交|保存|确定|确认|禁用|启用|delete|remove|logout|submit|save|confirm|reset)',
    re.I,
)


@dataclass
class CrawlOptions:
    start_url: str
    login_url: str = ''
    extra_start_urls: tuple = ()
    username: str = ''
    password: str = ''
    username_selector: str = ''
    password_selector: str = ''
    submit_selector: str = ''
    max_pages: int = 30
    max_depth: int = 3
    max_actions: int = 1000
    max_actions_per_page: int = 80
    timeout_minutes: int = 180
    retry_count: int = 1
    allow_destructive_actions: bool = False
    headless: bool = True
    timeout_ms: int = 15000
    sync_elements: bool = False
    max_states_per_route: int = 40
    max_repeated_trigger_per_route: int = 8
    max_same_url_visits: int = 80
    action_blacklist_keywords: tuple = ()
    blocked_route_patterns: tuple = ()
    allowed_route_patterns: tuple = ()
    rediscover_clicked_actions_on_resume: bool = False
    crawl_mode: str = 'smart'
    menu_container_selector: str = ''
    menu_max_items: int = 300


class DbThreadRunner:
    """Run Django ORM work outside Playwright's sync API event-loop thread."""

    def __init__(self):
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='page-graph-db')

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        self.executor.shutdown(wait=True)

    def __call__(self, func, *args, **kwargs):
        def run():
            close_old_connections()
            try:
                return func(*args, **kwargs)
            finally:
                close_old_connections()

        return self.executor.submit(run).result()


class PageGraphCrawlTimeout(RuntimeError):
    pass


class PageGraphCrawlCancelled(RuntimeError):
    pass


class PageGraphCrawlPaused(RuntimeError):
    pass


class PageGraphCrawlSuperseded(RuntimeError):
    pass


def initial_graph_progress(options, started_at=None):
    return {
        'stage': 'pending',
        'current_url': '',
        'visited_count': 0,
        'queued_count': 0,
        'discovered_state_count': 0,
        'visited_state_count': 0,
        'pending_state_count': 0,
        'coverage_status': 'unknown',
        'coverage_message': '',
        'termination_reason': '',
        'clicked_count': 0,
        'failed_action_count': 0,
        'node_count': 0,
        'edge_count': 0,
        'element_count': 0,
        'synced_element_count': 0,
        'max_pages': options.max_pages,
        'max_depth': options.max_depth,
        'max_actions': options.max_actions,
        'max_actions_per_page': options.max_actions_per_page,
        'timeout_minutes': options.timeout_minutes,
        'started_at': started_at.isoformat() if started_at else '',
        'updated_at': timezone.now().isoformat(),
    }


def update_graph_status(graph_id, **fields):
    close_old_connections()
    fields['updated_at'] = timezone.now()
    try:
        UIPageGraph.objects.filter(id=graph_id).update(**fields)
    except Exception:
        close_old_connections()
        UIPageGraph.objects.filter(id=graph_id).update(**fields)
    finally:
        close_old_connections()


def update_graph_progress(graph_id, **progress_updates):
    close_old_connections()
    run_id_guard = progress_updates.pop('run_id_guard', None)
    graph = UIPageGraph.objects.filter(id=graph_id).only('progress', 'crawl_state').first()
    if not graph:
        return
    if run_id_guard and str((graph.crawl_state or {}).get('current_run_id') or '') != str(run_id_guard):
        return
    progress = dict(graph.progress or {})
    progress.update(progress_updates)
    progress['updated_at'] = timezone.now().isoformat()
    update_graph_status(graph_id, progress=progress, heartbeat_at=timezone.now())


def update_graph_crawl_state(graph_id, **state_updates):
    close_old_connections()
    run_id_guard = state_updates.pop('run_id_guard', None)
    graph = UIPageGraph.objects.filter(id=graph_id).only('crawl_state').first()
    if not graph:
        return
    if run_id_guard and str((graph.crawl_state or {}).get('current_run_id') or '') != str(run_id_guard):
        return
    state = dict(graph.crawl_state or {})
    state.update(state_updates)
    state['updated_at'] = timezone.now().isoformat()
    update_graph_status(graph_id, crawl_state=state, heartbeat_at=timezone.now())


def json_safe(value, fallback=None):
    try:
        return json.loads(json.dumps(value, ensure_ascii=False, default=str))
    except Exception:
        return fallback


def serialize_queue_snapshot(snapshot, depth=None, action_path=None):
    normalized = normalize_snapshot_payload(snapshot) or {}
    for key in ('state_key', 'seed_url', '_configured_seed'):
        if key in (snapshot or {}):
            normalized[key] = snapshot.get(key)
    if depth is not None:
        normalized['depth'] = int(depth or 0)
    elif 'depth' in (snapshot or {}):
        normalized['depth'] = int(snapshot.get('depth') or 0)
    normalized['action_path'] = json_safe(
        action_path if action_path is not None else (snapshot or {}).get('action_path') or [],
        [],
    )
    if not normalized.get('state_key'):
        normalized['state_key'] = state_key_for_snapshot(normalized)
    return normalized


def serialize_source_edge(source_edge):
    if not source_edge:
        return None
    edge = {}
    for key in ('action_type', 'trigger_text', 'locator_strategy', 'locator_value', 'keywords', 'metadata'):
        if key in source_edge:
            edge[key] = json_safe(source_edge.get(key), [] if key == 'keywords' else {})
    source_node = source_edge.get('source_node')
    if source_node:
        edge['source_node_id'] = getattr(source_node, 'id', None)
        edge['source_node_route_key'] = getattr(source_node, 'route_key', '') or ''
    return edge


def serialize_pending_queue(queue, limit=PAGE_GRAPH_MAX_STORED_PENDING_SNAPSHOTS):
    snapshots = []
    for item in list(queue or [])[:limit]:
        try:
            snapshot, depth, source_edge, action_path, action_entry_url = item
        except Exception:
            continue
        snapshots.append({
            'snapshot': serialize_queue_snapshot(snapshot, depth=depth, action_path=action_path),
            'depth': int(depth or 0),
            'source_edge': serialize_source_edge(source_edge),
            'action_path': json_safe(action_path or [], []),
            'action_entry_url': normalize_url(action_entry_url or (snapshot or {}).get('url') or ''),
        })
    return snapshots


def restore_source_edge(graph_id, edge_payload):
    if not edge_payload:
        return None
    source_node = None
    source_node_id = edge_payload.get('source_node_id')
    if source_node_id:
        source_node = UIPageNode.objects.filter(graph_id=graph_id, id=source_node_id).first()
    if not source_node and edge_payload.get('source_node_route_key'):
        source_node = UIPageNode.objects.filter(
            graph_id=graph_id,
            route_key=edge_payload.get('source_node_route_key'),
        ).first()
    if not source_node:
        return None
    return {
        'source_node': source_node,
        'action_type': edge_payload.get('action_type') or 'click',
        'trigger_text': edge_payload.get('trigger_text') or '',
        'locator_strategy': edge_payload.get('locator_strategy') or '',
        'locator_value': edge_payload.get('locator_value') or '',
        'keywords': edge_payload.get('keywords') or [],
        'metadata': edge_payload.get('metadata') or {},
    }


def load_resume_state_queue(graph_id, max_depth):
    graph = UIPageGraph.objects.filter(id=graph_id).only('crawl_state').first()
    state = dict((graph.crawl_state if graph else {}) or {})
    queue = []
    seen = set()
    for payload in state.get('pending_snapshots') or []:
        if not isinstance(payload, dict):
            continue
        snapshot = payload.get('snapshot') if isinstance(payload.get('snapshot'), dict) else {}
        snapshot = serialize_queue_snapshot(
            snapshot,
            depth=payload.get('depth'),
            action_path=payload.get('action_path') or snapshot.get('action_path') or [],
        )
        state_key = snapshot.get('state_key') or state_key_for_snapshot(snapshot)
        if not state_key or state_key in seen:
            continue
        depth = max(0, min(int(payload.get('depth') or snapshot.get('depth') or 0), max_depth))
        action_path = payload.get('action_path') or snapshot.get('action_path') or []
        action_entry_url = normalize_url(payload.get('action_entry_url') or snapshot.get('url') or '')
        queue.append((
            snapshot,
            depth,
            restore_source_edge(graph_id, payload.get('source_edge') or {}),
            action_path,
            action_entry_url,
        ))
        seen.add(state_key)
    clicked_actions = set(state.get('clicked_actions') or [])
    return queue, clicked_actions


def persist_graph_queue_state(
    graph_id,
    queued,
    visited,
    queue,
    clicked_actions,
    current_depth,
    coverage,
    loop_guard_skipped_count=0,
    loop_guard_reason='',
    run_id=None,
):
    pending_keys = set(queued or set()) - set(visited or set())
    update_graph_crawl_state(
        graph_id,
        queued=list(queued or [])[-500:],
        discovered=list(queued or [])[-5000:],
        visited=list(visited or [])[-5000:],
        pending=list(pending_keys)[-5000:],
        pending_snapshots=serialize_pending_queue(queue),
        clicked_actions=list(clicked_actions or [])[-2000:],
        current_depth=current_depth,
        coverage=coverage,
        loop_guard_skipped_count=loop_guard_skipped_count,
        loop_guard_reason=loop_guard_reason,
        run_id_guard=run_id,
    )


def build_menu_coverage_snapshot(menu_items, statuses=None, diagnostics=None):
    items = []
    statuses = statuses or {}
    counters = Counter()
    for index, raw_item in enumerate(menu_items or []):
        if not isinstance(raw_item, dict):
            continue
        item_id = str(raw_item.get('id') or f'menu-{index + 1}')
        status_info = statuses.get(item_id) or {}
        status = status_info.get('status') or 'pending'
        counters[status] += 1
        item = {
            'id': item_id,
            'text': compact_text(raw_item.get('text') or raw_item.get('label'), 160),
            'path': compact_text(raw_item.get('path'), 240),
            'level': int(raw_item.get('level') or 0),
            'href': normalize_url(raw_item.get('href') or ''),
            'route_key': route_key_for_url(raw_item.get('href') or raw_item.get('url') or ''),
            'status': status,
        }
        for key in ('url', 'actual_url', 'state_key', 'error'):
            if status_info.get(key):
                item[key] = compact_text(status_info.get(key), 500)
        items.append(item)
    total = len(items)
    visited = counters.get('visited', 0)
    failed = counters.get('failed', 0)
    blocked = counters.get('blocked', 0)
    pending = max(0, total - visited - failed - blocked)
    return {
        'mode': 'menu_driven',
        'total': total,
        'visited': visited,
        'failed': failed,
        'blocked': blocked,
        'pending': pending,
        'items': items[:500],
        'diagnostics': diagnostics or {},
    }


def update_graph_menu_coverage(graph_id, menu_items, statuses=None, run_id=None, diagnostics=None):
    coverage = build_menu_coverage_snapshot(menu_items, statuses, diagnostics)
    update_graph_crawl_state(
        graph_id,
        menu_coverage=coverage,
        run_id_guard=run_id,
    )
    return coverage


def merge_menu_coverage_into_coverage(coverage, menu_coverage):
    if not menu_coverage:
        return coverage
    merged = dict(coverage or {})
    total = int(menu_coverage.get('total') or 0)
    visited = int(menu_coverage.get('visited') or 0)
    failed = int(menu_coverage.get('failed') or 0)
    blocked = int(menu_coverage.get('blocked') or 0)
    pending = int(menu_coverage.get('pending') or 0)
    merged.update({
        'crawl_mode': 'menu_driven',
        'menu_total': total,
        'menu_visited': visited,
        'menu_failed': failed,
        'menu_blocked': blocked,
        'menu_pending': pending,
    })
    if total:
        menu_message = f'菜单覆盖 {visited}/{total}，失败 {failed}，待访问 {pending}'
        if pending or failed:
            merged['coverage_status'] = 'incomplete'
            merged['termination_reason'] = merged.get('termination_reason') or 'menu_remaining'
        current_message = merged.get('coverage_message') or ''
        if menu_message not in current_message:
            merged['coverage_message'] = f'{menu_message}；{current_message}' if current_message else menu_message
    elif menu_coverage.get('mode') == 'menu_driven':
        menu_message = '菜单驱动未发现菜单项，请确认起始地址已进入管理模式首页，或填写菜单容器 CSS'
        merged['coverage_status'] = 'incomplete'
        merged['termination_reason'] = 'menu_not_discovered'
        current_message = merged.get('coverage_message') or ''
        if menu_message not in current_message:
            merged['coverage_message'] = f'{menu_message}；{current_message}' if current_message else menu_message
    return merged


def final_graph_progress(graph_id, options, status, summary=None, error_message=''):
    close_old_connections()
    graph = UIPageGraph.objects.filter(id=graph_id).only('progress', 'crawl_state').first()
    progress = dict((graph.progress if graph else {}) or initial_graph_progress(options))
    progress.update({
        'stage': status,
        'status': status,
        'error_message': error_message,
        'updated_at': timezone.now().isoformat(),
    })
    coverage = dict((summary or {}).get('coverage') or {})
    menu_coverage = dict((summary or {}).get('menu_coverage') or (graph.crawl_state if graph else {}).get('menu_coverage') or {})
    if not coverage:
        coverage = build_coverage_from_state(
            progress,
            graph.crawl_state if graph else {},
            options,
            status=status,
            error_message=error_message,
        )
    coverage = merge_menu_coverage_into_coverage(coverage, menu_coverage)
    if summary:
        progress.update({
            'node_count': summary.get('pages', progress.get('node_count', 0)),
            'edge_count': summary.get('edges', progress.get('edge_count', 0)),
            'element_count': summary.get('elements', progress.get('element_count', 0)),
            'synced_element_count': summary.get('synced_elements', progress.get('synced_element_count', 0)),
        })
    progress.update(coverage)
    return progress


def build_coverage_snapshot(
    discovered,
    visited,
    pending,
    clicked_count,
    failed_action_count,
    options,
    status='running',
    error_message='',
    loop_guard_skipped_count=0,
    loop_guard_reason='',
):
    discovered_count = len(discovered or [])
    visited_count = len(visited or [])
    pending_count = len(pending or [])
    max_pages_reached = visited_count >= options.max_pages or discovered_count >= options.max_pages
    max_actions_reached = clicked_count >= options.max_actions
    if status == 'completed':
        if pending_count <= 0 and not max_pages_reached and not max_actions_reached:
            coverage_status = 'explored'
            termination_reason = 'queue_empty'
            coverage_message = '当前已发现的待展开队列已清空，不代表业务页面全量覆盖；如有遗漏请补充入口或放宽过滤配置后继续'
        elif max_pages_reached:
            coverage_status = 'limited'
            termination_reason = 'max_pages_reached'
            coverage_message = f'已达到最大页面节点数 {options.max_pages}，可能仍有页面未爬取'
        elif max_actions_reached:
            coverage_status = 'limited'
            termination_reason = 'max_actions_reached'
            coverage_message = f'已达到最大操作数 {options.max_actions}，可能仍有操作路径未展开'
        elif pending_count > 0:
            coverage_status = 'incomplete'
            termination_reason = 'pending_states_remaining'
            coverage_message = f'仍有 {pending_count} 个已发现状态未展开，建议继续爬取'
        else:
            coverage_status = 'explored'
            termination_reason = 'queue_empty'
            coverage_message = '当前已发现的待展开队列已清空'
    elif status == 'timeout':
        coverage_status = 'incomplete'
        termination_reason = 'timeout'
        coverage_message = error_message or '爬取超时，仍可能有页面未展开'
    elif status == 'cancelled':
        coverage_status = 'incomplete'
        termination_reason = 'cancelled'
        coverage_message = error_message or '爬取已取消，仍可能有页面未展开'
    elif status == 'paused':
        coverage_status = 'incomplete'
        termination_reason = 'paused'
        coverage_message = error_message or '爬取已暂停，可点击“继续”恢复剩余队列'
    elif status == 'failed':
        coverage_status = 'failed'
        termination_reason = 'failed'
        coverage_message = error_message or '爬取失败'
    elif status == 'running':
        coverage_status = 'running'
        termination_reason = ''
        coverage_message = f'正在爬取，待展开 {pending_count} 个状态'
    else:
        coverage_status = 'unknown'
        termination_reason = ''
        coverage_message = ''

    return {
        'coverage_status': coverage_status,
        'coverage_message': coverage_message,
        'termination_reason': termination_reason,
        'discovered_state_count': discovered_count,
        'visited_state_count': visited_count,
        'pending_state_count': pending_count,
        'queued_count': pending_count,
        'visited_count': visited_count,
        'max_pages_reached': max_pages_reached,
        'max_actions_reached': max_actions_reached,
        'loop_guard_skipped_count': int(loop_guard_skipped_count or 0),
        'loop_guard_reason': loop_guard_reason or '',
    }


def build_coverage_from_state(progress, crawl_state, options, status='running', error_message=''):
    state = crawl_state or {}
    discovered = set(state.get('discovered') or state.get('queued') or [])
    visited = set(state.get('visited') or [])
    pending = set(state.get('pending') or [])
    if not pending and discovered:
        pending = discovered - visited
    progress_pending = int((progress or {}).get('pending_state_count') or (progress or {}).get('queued_count') or 0)
    if progress_pending > len(pending):
        pending.update(f'__pending__{index}' for index in range(progress_pending - len(pending)))
    if len(discovered) < len(visited) + len(pending):
        discovered.update(visited)
        discovered.update(pending)
    clicked_count = int((progress or {}).get('clicked_count') or len(state.get('clicked_actions') or []))
    failed_action_count = int((progress or {}).get('failed_action_count') or 0)
    return build_coverage_snapshot(
        discovered,
        visited,
        pending,
        clicked_count,
        failed_action_count,
        options,
        status=status,
        error_message=error_message,
    )


def ensure_graph_not_timed_out(started_at, options):
    if started_at and timezone.now() - started_at > timedelta(minutes=options.timeout_minutes):
        raise PageGraphCrawlTimeout(f'页面图谱爬取超过最大运行时长 {options.timeout_minutes} 分钟，已自动终止')


def login_timeout_seconds_for_options(options):
    timeout_ms = int(getattr(options, 'timeout_ms', 15000) or 15000)
    timeout_seconds = max(60, int(timeout_ms / 1000) * 6)
    return min(timeout_seconds, PAGE_GRAPH_LOGIN_MAX_TIMEOUT_SECONDS)


def ensure_graph_active(graph_id):
    close_old_connections()
    status = UIPageGraph.objects.filter(id=graph_id).values_list('status', flat=True).first()
    if status == 'cancelled':
        raise PageGraphCrawlCancelled('页面图谱爬取已取消')
    if status == 'paused':
        raise PageGraphCrawlPaused('页面图谱爬取已暂停')


def ensure_graph_active(graph_id, run_id=None):
    close_old_connections()
    graph = UIPageGraph.objects.filter(id=graph_id).only('status', 'crawl_state').first()
    if not graph:
        raise PageGraphCrawlSuperseded('Page graph crawl task no longer exists')
    if run_id:
        current_run_id = str((graph.crawl_state or {}).get('current_run_id') or '')
        if current_run_id != str(run_id):
            raise PageGraphCrawlSuperseded('Page graph crawl task has been superseded by a newer run')
    if graph.status == 'cancelled':
        raise PageGraphCrawlCancelled('Page graph crawl was cancelled')
    if graph.status == 'paused':
        raise PageGraphCrawlPaused('Page graph crawl was paused')
    if graph.status == 'timeout':
        raise PageGraphCrawlSuperseded('Page graph crawl has already timed out')


def graph_run_is_current(graph_id, run_id):
    if not run_id:
        return True
    graph = UIPageGraph.objects.filter(id=graph_id).only('crawl_state').first()
    if not graph:
        return False
    return str((graph.crawl_state or {}).get('current_run_id') or '') == str(run_id)


def mark_stale_page_graphs(timeout_minutes=PAGE_GRAPH_STALE_RUNNING_MINUTES):
    threshold = timezone.now() - timedelta(minutes=timeout_minutes)
    process_start_threshold = PAGE_GRAPH_PROCESS_STARTED_AT - timedelta(seconds=PAGE_GRAPH_RESTART_GRACE_SECONDS)
    stale_graphs = list(
        UIPageGraph.objects.filter(
            status__in=['pending', 'running'],
        ).filter(
            models.Q(heartbeat_at__lt=threshold) |
            models.Q(heartbeat_at__isnull=True, started_at__lt=threshold) |
            models.Q(heartbeat_at__isnull=True, started_at__isnull=True, created_at__lt=threshold) |
            models.Q(heartbeat_at__lt=process_start_threshold) |
            models.Q(heartbeat_at__isnull=True, started_at__lt=process_start_threshold) |
            models.Q(heartbeat_at__isnull=True, started_at__isnull=True, created_at__lt=process_start_threshold)
        )
    )
    stale_by_id = {graph.id: (graph, 'stale') for graph in stale_graphs}
    login_threshold = timezone.now() - timedelta(seconds=PAGE_GRAPH_LOGIN_STALE_SECONDS)
    login_stale_graphs = UIPageGraph.objects.filter(
        status='running',
        heartbeat_at__lt=login_threshold,
    )
    for graph in login_stale_graphs:
        if str((graph.progress or {}).get('stage') or '') == 'login':
            stale_by_id.setdefault(graph.id, (graph, 'login_stalled'))
    now = timezone.now()
    for graph, stale_reason in stale_by_id.values():
        restarted_before_graph_finished = (
            (graph.heartbeat_at and graph.heartbeat_at < process_start_threshold)
            or (not graph.heartbeat_at and graph.started_at and graph.started_at < process_start_threshold)
            or (not graph.heartbeat_at and not graph.started_at and graph.created_at < process_start_threshold)
        )
        message = f'页面图谱爬取心跳超过 {timeout_minutes} 分钟未更新，已自动标记为超时'
        if stale_reason == 'login_stalled':
            message = '页面图谱爬取卡在登录阶段，心跳超过 2 分钟未更新，已自动标记为超时，可点击“继续”重试'
        elif restarted_before_graph_finished:
            message = '页面图谱爬取任务在后端重启后已中断，已自动标记为超时，可点击“继续”恢复爬取'
        else:
            message = f'页面图谱爬取心跳超过 {timeout_minutes} 分钟未更新，已自动标记为超时，可点击“继续”恢复爬取'
        progress = dict(graph.progress or {})
        options = SimpleNamespace(
            max_pages=int((graph.crawl_config or {}).get('max_pages') or progress.get('max_pages') or 30),
            max_actions=int((graph.crawl_config or {}).get('max_actions') or progress.get('max_actions') or 1000),
        )
        coverage = build_coverage_from_state(
            progress,
            graph.crawl_state or {},
            options,
            status='timeout',
            error_message=message,
        )
        progress.update({'stage': 'timeout', 'status': 'timeout', 'error_message': message, 'updated_at': now.isoformat(), **coverage})
        crawl_state = dict(graph.crawl_state or {})
        current_run_id = crawl_state.get('current_run_id')
        if current_run_id:
            crawl_state['timed_out_run_id'] = current_run_id
        crawl_state['current_run_id'] = ''
        crawl_state['coverage'] = coverage
        crawl_state['updated_at'] = now.isoformat()
        UIPageGraph.objects.filter(id=graph.id).update(
            status='timeout',
            error_message=message,
            completed_at=now,
            heartbeat_at=now,
            progress=progress,
            crawl_state=crawl_state,
            updated_at=now,
        )
    return len(stale_by_id)


def normalize_url(url):
    cleaned = str(url or '').strip()
    if not cleaned:
        return ''
    parsed = urlparse(cleaned)
    suffix = f'#{parsed.fragment}' if parsed.fragment else ''
    path_part = cleaned[:-len(suffix)] if suffix else cleaned
    if suffix and parsed.path in {'', '/'} and not parsed.query:
        base = f'{parsed.scheme}://{parsed.netloc}/' if parsed.scheme and parsed.netloc else path_part
        return base + suffix
    return path_part.rstrip('/') + suffix if path_part.rstrip('/') else cleaned


def route_key_for_url(url):
    parsed = urlparse(normalize_url(url))
    path = parsed.path or '/'
    query = f'?{parsed.query}' if parsed.query else ''
    fragment = f'#{parsed.fragment}' if parsed.fragment else ''
    if fragment and path != '/' and not path.endswith('/'):
        path = f'{path}/'
    return f'{path}{query}{fragment}'[:500]


def same_origin(url, base_url):
    parsed_url = urlparse(url)
    parsed_base = urlparse(base_url)
    return (
        parsed_url.scheme in {'http', 'https'}
        and parsed_base.scheme in {'http', 'https'}
        and parsed_url.netloc == parsed_base.netloc
    )


def compact_text(value, limit=500):
    text = re.sub(r'\s+', ' ', str(value or '')).strip()
    return text[:limit]


def normalize_keyword_text(value):
    return re.sub(r'[\s_\-（）()【】\[\]:：,，.。/\\]+', '', str(value or '').strip().lower())


def extract_keywords(*values, limit=20):
    keywords = []
    for value in values:
        text = str(value or '')
        for token in re.findall(r'[\u4e00-\u9fff]{2,12}|[A-Za-z][A-Za-z0-9_\-]{1,40}', text):
            token = token.strip()
            normalized = normalize_keyword_text(token)
            if normalized and normalized not in {normalize_keyword_text(item) for item in keywords}:
                keywords.append(token[:40])
            if len(keywords) >= limit:
                return keywords
    return keywords


def trigger_key_for_action(action):
    text = compact_text(action.get('text') or action.get('name') or action.get('href') or '', 120)
    normalized = normalize_keyword_text(text)
    if normalized:
        return normalized[:120]
    return '|'.join([
        str(action.get('kind') or ''),
        str(action.get('locator_strategy') or ''),
        compact_text(action.get('locator_value'), 120),
    ])[:200]


def loop_guard_reject_reason(snapshot, action, options, route_state_counts, route_trigger_counts, same_url_visit_counts):
    url = normalize_url(snapshot.get('url') or '')
    route_key = route_key_for_url(url)
    trigger_key = trigger_key_for_action(action or {})
    if route_key and route_state_counts[route_key] >= options.max_states_per_route:
        return f'route_state_limit:{route_key}'
    if route_key and trigger_key and route_trigger_counts[route_key][trigger_key] >= options.max_repeated_trigger_per_route:
        return f'route_trigger_limit:{route_key}:{trigger_key}'
    if url and same_url_visit_counts[url] >= options.max_same_url_visits:
        return f'same_url_limit:{url}'
    return ''


def dedupe_node_group_key(node):
    url_route = route_key_for_url(getattr(node, 'url', '') or '')
    title = normalize_keyword_text(getattr(node, 'title', '') or '')
    metadata = getattr(node, 'metadata', None) or {}
    semantic = normalize_keyword_text(
        metadata.get('function_title')
        or metadata.get('semantic_title')
        or metadata.get('raw_semantic_title')
        or metadata.get('modal_title')
        or metadata.get('heading_text')
        or ''
    )
    text = normalize_keyword_text(getattr(node, 'page_text', '') or '')
    text = re.sub(r'\d{4,}|[a-f0-9]{12,}', '', text, flags=re.I)
    text_signature = hashlib.sha1(text[:1600].encode('utf-8', errors='ignore')).hexdigest()[:10] if text else ''
    if url_route:
        return '|'.join([url_route, title[:120], semantic[:120], text_signature])
    route_key = str(getattr(node, 'route_key', '') or '')
    base_route = route_key.split('::state:', 1)[0] if '::state:' in route_key else route_key
    return '|'.join([base_route, title[:120], semantic[:120], text_signature])


def cleanup_duplicate_page_graph_elements(graph):
    seen = set()
    duplicate_ids = []
    for element in UIPageElement.objects.filter(graph=graph).order_by('id').only(
        'id',
        'page_node_id',
        'name',
        'element_type',
        'text',
        'locator_strategy',
        'locator_value',
        'dom_signature',
    ):
        key = (
            element.page_node_id,
            normalize_keyword_text(element.name),
            normalize_keyword_text(element.element_type),
            normalize_keyword_text(element.text),
            normalize_keyword_text(element.locator_strategy),
            compact_text(element.locator_value, 500),
            element.dom_signature or '',
        )
        if key in seen:
            duplicate_ids.append(element.id)
        else:
            seen.add(key)
    if not duplicate_ids:
        return 0
    UIPageEdge.objects.filter(graph=graph, trigger_element_id__in=duplicate_ids).update(trigger_element=None)
    return UIPageElement.objects.filter(id__in=duplicate_ids).delete()[0]


def node_keep_score(node):
    metadata = node.metadata or {}
    score = 0
    score += 8 if compact_text(node.title) else 0
    score += 4 if compact_text(node.page_text) else 0
    score += min(len(node.keywords or []), 10)
    score += 6 if metadata.get('function_title') else 0
    score += 4 if metadata.get('breadcrumb_text') else 0
    score += 4 if metadata.get('active_navigation_text') else 0
    score += 3 if metadata.get('modal_title') else 0
    score += 2 if metadata.get('action_path_titles') else 0
    score += min(int(getattr(node, '_element_count', 0) or 0), 20)
    score += min(int(getattr(node, '_incoming_count', 0) or 0), 20)
    score += min(int(getattr(node, '_outgoing_count', 0) or 0), 20)
    return score


def merge_unique_list(*values, limit=80):
    merged = []
    seen = set()
    for value in values:
        items = value if isinstance(value, (list, tuple, set)) else [value]
        for item in items:
            if item is None:
                continue
            text = compact_text(item, 200)
            normalized = normalize_keyword_text(text)
            if not normalized or normalized in seen:
                continue
            seen.add(normalized)
            merged.append(text)
            if len(merged) >= limit:
                return merged
    return merged


def merge_node_metadata(keep_node, duplicate_nodes):
    metadata = dict(keep_node.metadata or {})
    duplicate_ids = list(metadata.get('merged_duplicate_node_ids') or [])
    duplicate_routes = list(metadata.get('merged_duplicate_route_keys') or [])
    action_titles = list(metadata.get('action_path_titles') or [])
    for node in duplicate_nodes:
        duplicate_ids.append(node.id)
        if node.route_key:
            duplicate_routes.append(node.route_key)
        node_metadata = node.metadata or {}
        for key in (
            'function_title',
            'semantic_title',
            'raw_semantic_title',
            'modal_title',
            'heading_text',
            'breadcrumb_text',
            'active_navigation_text',
            'document_title',
        ):
            if not metadata.get(key) and node_metadata.get(key):
                metadata[key] = node_metadata.get(key)
        action_titles = merge_unique_list(action_titles, node_metadata.get('action_path_titles') or [], limit=60)
    metadata['deduped'] = True
    seen_ids = set()
    merged_ids = []
    for item in duplicate_ids:
        try:
            node_id = int(item)
        except (TypeError, ValueError):
            continue
        if node_id in seen_ids:
            continue
        seen_ids.add(node_id)
        merged_ids.append(node_id)
        if len(merged_ids) >= 500:
            break
    metadata['merged_duplicate_node_ids'] = merged_ids
    metadata['merged_duplicate_route_keys'] = merge_unique_list(duplicate_routes, limit=500)
    metadata['deduped_at'] = timezone.now().isoformat()
    metadata['dedupe_group_key'] = dedupe_node_group_key(keep_node)
    metadata['action_path_titles'] = action_titles
    return metadata


def cleanup_duplicate_page_graph_nodes(graph):
    if graph.status in {'pending', 'running'}:
        raise ValueError('图谱正在爬取中，请先暂停或取消后再清理重复节点')

    with transaction.atomic():
        nodes = list(
            UIPageNode.objects.filter(graph=graph)
            .annotate(
                _element_count=models.Count('elements', distinct=True),
                _incoming_count=models.Count('incoming_edges', distinct=True),
                _outgoing_count=models.Count('outgoing_edges', distinct=True),
            )
            .order_by('id')
        )
        groups = defaultdict(list)
        for node in nodes:
            group_key = dedupe_node_group_key(node)
            if group_key:
                groups[group_key].append(node)

        removed_nodes = 0
        rewired_edges = 0
        moved_elements = 0
        merged_groups = 0
        keep_by_removed_id = {}

        for group_nodes in groups.values():
            if len(group_nodes) <= 1:
                continue
            keep_node = sorted(group_nodes, key=lambda item: (-node_keep_score(item), item.id))[0]
            duplicate_nodes = [item for item in group_nodes if item.id != keep_node.id]
            duplicate_ids = [item.id for item in duplicate_nodes]
            if not duplicate_ids:
                continue

            rewired_edges += UIPageEdge.objects.filter(graph=graph, source_id__in=duplicate_ids).update(source=keep_node)
            rewired_edges += UIPageEdge.objects.filter(graph=graph, target_id__in=duplicate_ids).update(target=keep_node)
            moved_elements += UIPageElement.objects.filter(graph=graph, page_node_id__in=duplicate_ids).update(page_node=keep_node)

            keep_node.keywords = merge_unique_list(keep_node.keywords or [], *[item.keywords or [] for item in duplicate_nodes], limit=80)
            if not compact_text(keep_node.page_text):
                keep_node.page_text = next((item.page_text for item in duplicate_nodes if compact_text(item.page_text)), keep_node.page_text)
            if not compact_text(keep_node.title):
                keep_node.title = next((item.title for item in duplicate_nodes if compact_text(item.title)), keep_node.title)
            keep_node.metadata = merge_node_metadata(keep_node, duplicate_nodes)
            keep_node.save(update_fields=['title', 'page_text', 'keywords', 'metadata', 'updated_at'])

            keep_by_removed_id.update({item.id: keep_node.id for item in duplicate_nodes})
            removed_nodes += len(duplicate_ids)
            merged_groups += 1
            UIPageNode.objects.filter(id__in=duplicate_ids).delete()

        deleted_self_edges = UIPageEdge.objects.filter(graph=graph, source_id=models.F('target_id')).delete()[0]
        deleted_duplicate_edges = 0
        seen_edges = set()
        duplicate_edge_ids = []
        for edge in UIPageEdge.objects.filter(graph=graph).order_by('id').only(
            'id', 'source_id', 'target_id', 'action_type', 'trigger_text', 'locator_strategy', 'locator_value'
        ):
            key = (
                edge.source_id,
                edge.target_id,
                normalize_keyword_text(edge.action_type),
                normalize_keyword_text(edge.trigger_text),
                normalize_keyword_text(edge.locator_strategy),
                compact_text(edge.locator_value, 500),
            )
            if key in seen_edges:
                duplicate_edge_ids.append(edge.id)
            else:
                seen_edges.add(key)
        if duplicate_edge_ids:
            deleted_duplicate_edges = UIPageEdge.objects.filter(id__in=duplicate_edge_ids).delete()[0]
        deleted_duplicate_elements = cleanup_duplicate_page_graph_elements(graph)

        now = timezone.now()
        node_count = UIPageNode.objects.filter(graph=graph).count()
        edge_count = UIPageEdge.objects.filter(graph=graph).count()
        element_count = UIPageElement.objects.filter(graph=graph).count()
        cleanup_result = {
            'merged_groups': merged_groups,
            'removed_nodes': removed_nodes,
            'rewired_edges': rewired_edges,
            'moved_elements': moved_elements,
            'deleted_duplicate_elements': deleted_duplicate_elements,
            'deleted_self_edges': deleted_self_edges,
            'deleted_duplicate_edges': deleted_duplicate_edges,
            'remaining_nodes': node_count,
            'remaining_edges': edge_count,
            'remaining_elements': element_count,
            'cleaned_at': now.isoformat(),
        }
        summary = dict(graph.summary or {})
        summary.update({
            'pages': node_count,
            'edges': edge_count,
            'elements': element_count,
            'dedupe_cleanup': cleanup_result,
        })
        progress = dict(graph.progress or {})
        progress.update({
            'node_count': node_count,
            'edge_count': edge_count,
            'element_count': element_count,
            'dedupe_cleanup': cleanup_result,
            'updated_at': now.isoformat(),
        })
        crawl_state = dict(graph.crawl_state or {})
        crawl_state['dedupe_cleanup'] = cleanup_result
        crawl_state['updated_at'] = now.isoformat()
        graph.summary = summary
        graph.progress = progress
        graph.crawl_state = crawl_state
        graph.save(update_fields=['summary', 'progress', 'crawl_state', 'updated_at'])

    return cleanup_result


GENERIC_PAGE_TITLE_RE = re.compile(
    r'^(dms|pimc|testhub|admin|system|platform|console|home|index|login|dashboard|管理系统|数据管理平台|首页|主页)$',
    re.I,
)


def split_identifier_words(value):
    text = compact_text(unquote(str(value or '')), 120)
    text = re.sub(r'([a-z])([A-Z])', r'\1 \2', text)
    text = re.sub(r'[_\-/]+', ' ', text)
    return compact_text(text, 120)


def is_useful_page_title(value):
    text = compact_text(value, 160)
    if len(text) < 2:
        return False
    if len(text) > 120:
        return False
    if re.fullmatch(r'[\d\W_]+', text):
        return False
    if is_dynamic_token(text):
        normalized = re.sub(r'[^A-Za-z0-9]+', '', text)
        if re.fullmatch(r'[A-Za-z]+', normalized) and re.search(r'[\s_\-]', text):
            return True
        return False
    return True


def is_generic_page_title(value):
    text = normalize_keyword_text(value)
    return not text or bool(GENERIC_PAGE_TITLE_RE.match(text))


def last_breadcrumb_title(value):
    text = compact_text(value, 240)
    if not text:
        return ''
    parts = [
        compact_text(item, 80)
        for item in re.split(r'\s*(?:>|/|»|›|\||-)\s*', text)
        if compact_text(item, 80)
    ]
    return parts[-1] if parts else text


def url_business_hints(url):
    parsed = urlparse(normalize_url(url))
    values = []
    candidates = []
    candidates.extend(parse_qsl(parsed.query, keep_blank_values=False))
    if parsed.fragment:
        fragment = parsed.fragment
        if '?' in fragment:
            _, fragment_query = fragment.split('?', 1)
            candidates.extend(parse_qsl(fragment_query, keep_blank_values=False))
        fragment_path = fragment.split('?', 1)[0].strip('/')
        if fragment_path:
            values.extend(split_identifier_words(part) for part in fragment_path.split('/')[-2:])
    meaningful_keys = {
        'pathid', 'path', 'route', 'routename', 'page', 'pagename', 'module',
        'modulename', 'menu', 'menuname', 'title', 'name', 'navigationtype',
    }
    ignored_keys = {'id', 'shellid', 'token', 'timestamp', 't', 'time', 'nonce', 'random'}
    for key, value in candidates:
        normalized_key = normalize_keyword_text(key)
        if normalized_key in ignored_keys:
            continue
        if normalized_key not in meaningful_keys and normalized_key.endswith('id'):
            continue
        hint = split_identifier_words(value)
        if hint and is_useful_page_title(hint):
            values.append(hint)
    seen = set()
    unique = []
    for item in values:
        normalized = normalize_keyword_text(item)
        if normalized and normalized not in seen:
            seen.add(normalized)
            unique.append(item)
    return unique[:5]


def select_semantic_page_title(snapshot):
    document_title = compact_text(snapshot.get('document_title') or snapshot.get('title'), 300)
    breadcrumb_title = last_breadcrumb_title(snapshot.get('breadcrumb_text'))
    candidates = [
        snapshot.get('modal_title'),
        snapshot.get('heading_text'),
        breadcrumb_title,
        snapshot.get('active_navigation_text'),
        *(snapshot.get('url_hints') or []),
        snapshot.get('semantic_title'),
    ]
    for candidate in candidates:
        text = compact_text(candidate, 120)
        if is_useful_page_title(text) and normalize_keyword_text(text) != normalize_keyword_text(document_title):
            return text
    if is_useful_page_title(document_title) and not is_generic_page_title(document_title):
        return document_title
    for candidate in candidates:
        text = compact_text(candidate, 120)
        if is_useful_page_title(text):
            return text
    return document_title


GENERIC_TITLE_PARTS = {
    '个人工作台', '工作台', '工作区', '首页', '主页', '门户', '系统首页',
    'home', 'homepage', 'dashboard', 'workbench', 'workspace', 'manage', 'management',
}
ACTION_PREFIX_RE = re.compile(
    r'^(访问|进入|打开|查看|前往|跳转到|点击|选择|更多|go\s+to|open|enter|view|click|select)\s*',
    re.I,
)


def normalize_title_part(value):
    text = compact_text(value, 80)
    if not text:
        return ''
    text = ACTION_PREFIX_RE.sub('', text).strip()
    text = re.sub(r'\s*(?:>|/|»|›|\||-)\s*', '-', text)
    text = compact_text(text.strip('- '), 80)
    if not is_useful_page_title(text):
        return ''
    return text


def split_title_parts(value):
    text = compact_text(value, 240)
    if not text:
        return []
    raw_parts = re.split(r'\s*(?:>|/|»|›|\||-)\s*', text)
    parts = []
    for part in raw_parts:
        normalized = normalize_title_part(part)
        if normalized:
            parts.append(normalized)
    return parts


def append_title_part(parts, value):
    normalized = normalize_title_part(value)
    if not normalized:
        return
    normalized_key = normalize_keyword_text(normalized)
    if normalized_key in {normalize_keyword_text(item) for item in GENERIC_TITLE_PARTS}:
        return
    if normalized_key in {normalize_keyword_text(item) for item in parts}:
        return
    parts.append(normalized)


def action_display_text(action):
    if not isinstance(action, dict):
        return ''
    return normalize_title_part(action.get('text') or action.get('name') or action.get('locator_value') or '')


def action_title_parts(action_path):
    parts = []
    for action in action_path or []:
        append_title_part(parts, action_display_text(action))
    return parts


def semantic_title_parts(snapshot):
    parts = []
    for value in [
        snapshot.get('breadcrumb_text'),
        snapshot.get('active_navigation_text'),
        snapshot.get('heading_text'),
        snapshot.get('modal_title'),
        snapshot.get('semantic_title'),
        *(snapshot.get('url_hints') or []),
    ]:
        for part in split_title_parts(value):
            append_title_part(parts, part)
    return parts


BUSINESS_MODULE_ALIASES = {
    'bpdesigner': '业务流程',
    'businessprocess': '业务流程',
    'business-process': '业务流程',
    'business-process-use': '业务流程',
    'businessprocessuse': '业务流程',
    'workflow': '业务流程',
    'shelldesigner': '功能设计',
    'shell-design': '功能设计',
    'permissioncontroller': '权限控制',
    'power-managemement': '权限控制',
    'powermanagement': '权限控制',
    'dataset': '数据集',
    'dynamicdataset': '动态数据集',
}
CREATE_ACTION_RE = re.compile(r'(新建|新增|创建|create|new|add)', re.I)
CREATE_CONTEXT_PREFIX_RE = re.compile(
    r'(功能设计|管理模式|个人工作台|工作区|自动化测试|公告|协同公司|应用|模块|菜单|'
    r'function|design|manage|management|workspace|automation|module|menu|app)',
    re.I,
)
DATA_TITLE_NOISE_RE = re.compile(
    r'(系统管理员|所属公司|高级搜索|搜索|^员\b|^ID\s*名称|所有者|状态|草稿|完成|'
    r'administrator|admin|search|owner|status|draft|completed)',
    re.I,
)


def infer_business_module_from_snapshot(snapshot):
    values = []
    values.extend(snapshot.get('url_hints') or [])
    values.extend(semantic_title_parts(snapshot))
    values.extend(action_title_parts(snapshot.get('action_path') or []))
    url = normalize_url(snapshot.get('url') or '')
    parsed = urlparse(url)
    values.extend([parsed.path, parsed.query, parsed.fragment])
    joined = ' '.join(compact_text(item, 200) for item in values if item)
    normalized_joined = normalize_keyword_text(joined)
    for key, label in BUSINESS_MODULE_ALIASES.items():
        if normalize_keyword_text(key) in normalized_joined:
            return label
    for label in {'业务流程', '工作区', '公告', '数据集', '动态数据集', '文档管理器', '数据管理器', '时序管理器', 'MDM管理器', '用户管理', '权限控制'}:
        if normalize_keyword_text(label) in normalized_joined:
            return label
    return ''


def refine_create_function_title(snapshot, merged):
    action_parts = action_title_parts(snapshot.get('action_path') or [])
    last_action = action_parts[-1] if action_parts else ''
    if not last_action or not CREATE_ACTION_RE.search(last_action):
        return ''
    module = infer_business_module_from_snapshot(snapshot)
    modal_title = normalize_title_part(snapshot.get('modal_title') or '')
    if modal_title and CREATE_ACTION_RE.search(modal_title) and module and normalize_keyword_text(module) in normalize_keyword_text(modal_title):
        return modal_title
    if module:
        alias_keys = {normalize_keyword_text(key) for key in BUSINESS_MODULE_ALIASES.keys()}
        module_key = normalize_keyword_text(module)
        prefix = []
        for part in merged:
            part_key = normalize_keyword_text(part)
            if not part_key or part_key == module_key or part_key in alias_keys or CREATE_ACTION_RE.search(part):
                continue
            if DATA_TITLE_NOISE_RE.search(part):
                continue
            if module_key not in part_key and not CREATE_CONTEXT_PREFIX_RE.search(part):
                continue
            prefix.append(part)
        prefix.extend([module, f'新建{module}'])
        result = []
        for part in prefix:
            append_title_part(result, part)
        return '-'.join(result[-6:])
    return ''


def build_function_title(snapshot):
    semantic_parts = semantic_title_parts(snapshot)
    action_parts = action_title_parts(snapshot.get('action_path') or [])
    merged = []

    for part in action_parts:
        append_title_part(merged, part)
    if semantic_parts:
        append_title_part(merged, semantic_parts[-1])

    if len(merged) <= 1:
        for part in semantic_parts:
            append_title_part(merged, part)

    create_title = refine_create_function_title(snapshot, merged)
    if create_title:
        return compact_text(create_title, 300)

    title = '-'.join(merged[-6:])
    return compact_text(title, 300)


def graph_node_snapshot(node, incoming_edge=None):
    metadata = dict(getattr(node, 'metadata', None) or {})
    action_titles = list(metadata.get('action_path_titles') or [])
    if incoming_edge and incoming_edge.trigger_text:
        trigger = compact_text(incoming_edge.trigger_text, 120)
        if trigger and normalize_keyword_text(trigger) not in {normalize_keyword_text(item) for item in action_titles}:
            action_titles.append(trigger)
    return {
        'url': getattr(node, 'url', '') or metadata.get('captured_url') or '',
        'url_hints': metadata.get('url_hints') or url_business_hints(getattr(node, 'url', '') or ''),
        'document_title': metadata.get('document_title') or getattr(node, 'title', '') or '',
        'heading_text': metadata.get('heading_text') or '',
        'breadcrumb_text': metadata.get('breadcrumb_text') or '',
        'active_navigation_text': metadata.get('active_navigation_text') or '',
        'modal_title': metadata.get('modal_title') or '',
        'semantic_title': metadata.get('raw_semantic_title') or metadata.get('semantic_title') or getattr(node, 'title', '') or '',
        'action_path': [{'text': item} for item in action_titles if item],
    }


def graph_node_display_title(node, incoming_edge=None):
    fallback = compact_text(
        getattr(node, 'title', '') or getattr(node, 'path', '') or getattr(node, 'url', ''),
        300,
    )
    snapshot = graph_node_snapshot(node, incoming_edge=incoming_edge)
    inferred = build_function_title(snapshot)
    if inferred and normalize_keyword_text(inferred) != normalize_keyword_text(fallback):
        return inferred
    return fallback


def graph_node_search_text(node, incoming_edge=None):
    metadata = dict(getattr(node, 'metadata', None) or {})
    snapshot = graph_node_snapshot(node, incoming_edge=incoming_edge)
    inferred_title = graph_node_display_title(node, incoming_edge=incoming_edge)
    values = [
        inferred_title,
        getattr(node, 'title', ''),
        getattr(node, 'path', ''),
        getattr(node, 'route_key', ''),
        getattr(node, 'url', ''),
        getattr(node, 'page_text', ''),
        ' '.join(getattr(node, 'keywords', None) or []),
        ' '.join(metadata.get('url_hints') or []),
        ' '.join(metadata.get('action_path_titles') or []),
        metadata.get('modal_title') or '',
        metadata.get('function_title') or '',
        metadata.get('semantic_title') or '',
        metadata.get('raw_semantic_title') or '',
    ]
    if incoming_edge:
        values.extend([
            incoming_edge.trigger_text or '',
            getattr(incoming_edge.source, 'title', ''),
            graph_node_display_title(incoming_edge.source),
            getattr(incoming_edge.source, 'url', ''),
            ' '.join(incoming_edge.keywords or []),
        ])
    module = infer_business_module_from_snapshot(snapshot)
    action_text = ' '.join(action_title_parts(snapshot.get('action_path') or []))
    if module and CREATE_ACTION_RE.search(action_text):
        values.extend([module, f'新建{module}', f'新增{module}', f'创建{module}'])
    return ' '.join(compact_text(item, 500) for item in values if item)


def first_soup_text(root, selectors, limit=160):
    for selector in selectors:
        try:
            for tag in root.select(selector):
                text = compact_text(
                    tag.get_text(' ', strip=True)
                    or tag.get('aria-label')
                    or tag.get('title')
                    or tag.get('data-title'),
                    limit,
                )
                if is_useful_page_title(text):
                    return text
        except Exception:
            continue
    return ''


def html_snapshot_context(soup, url):
    body = soup.body or soup
    heading_text = first_soup_text(body, [
        'h1', 'h2', '.page-title', '.page-header-title', '.page-name',
        '[class*="page-title"]', '[class*="PageTitle"]', '[data-testid*="title"]',
        '[data-test*="title"]', '[aria-level="1"]', '[aria-level="2"]',
    ])
    breadcrumb_text = first_soup_text(body, [
        '.breadcrumb', '.breadcrumbs', '.el-breadcrumb', '.ant-breadcrumb',
        '[class*="breadcrumb"]', '[class*="Breadcrumb"]', '[aria-label*="breadcrumb"]',
    ], 240)
    active_navigation_text = first_soup_text(body, [
        '.el-menu-item.is-active', '.ant-menu-item-selected', '.router-link-active',
        '[aria-current="page"]', '[role="menuitem"][aria-selected="true"]',
        '[role="tab"][aria-selected="true"]', '.is-active', '.active', '.selected',
    ])
    return {
        'document_title': compact_text(soup.title.get_text(' ', strip=True) if soup.title else '', 300),
        'heading_text': heading_text,
        'breadcrumb_text': breadcrumb_text,
        'active_navigation_text': active_navigation_text,
        'url_hints': url_business_hints(url),
    }


def infer_element_type(tag, input_type, role, text):
    tag = str(tag or '').lower()
    input_type = str(input_type or '').lower()
    role = str(role or '').lower()
    if tag == 'input':
        if input_type in {'checkbox'}:
            return 'CHECKBOX'
        if input_type in {'radio'}:
            return 'RADIO'
        return 'INPUT'
    if tag == 'textarea':
        return 'INPUT'
    if tag == 'select' or role in {'combobox', 'listbox', 'option'}:
        return 'DROPDOWN'
    if tag == 'a' or role == 'link':
        return 'LINK'
    if tag == 'button' or role in {'button', 'menuitem', 'tab'}:
        return 'BUTTON'
    if tag == 'img':
        return 'IMAGE'
    if '表' in str(text or '') or tag == 'table':
        return 'TABLE'
    return 'CONTAINER'


CLICKABLE_GRAPH_ROLES = {'button', 'link', 'menuitem', 'tab', 'treeitem', 'option'}
CLICKABLE_GRAPH_TAGS = {'a', 'button'}


def is_clickable_graph_element(item):
    attrs = item.get('attributes') or {}
    tag = str(item.get('tag') or '').lower()
    role = str(item.get('role') or attrs.get('role') or '').lower()
    if tag in {'input', 'textarea', 'select'} and role not in CLICKABLE_GRAPH_ROLES:
        return False
    if tag in CLICKABLE_GRAPH_TAGS or role in CLICKABLE_GRAPH_ROLES:
        return True
    if attrs.get('data-page-graph-clickable') == 'true':
        return True
    tabindex = str(attrs.get('tabindex') or '').strip()
    if tabindex and tabindex != '-1':
        return True
    class_name = str(attrs.get('class') or '')
    text = compact_text(item.get('text') or attrs.get('aria-label') or attrs.get('title'), 120)
    actionable_class = re.search(
        r'(workspace|workbench|module|app|card|tile|entry|menu|nav|link|item|tab|route|portal|shortcut|quick)',
        class_name,
        re.I,
    )
    actionable_text = re.search(
        r'(访问|进入|打开|查看|详情|更多|工作区|自动化|测试|管理|中心|列表|配置|设置|查询|搜索|新增|新建|创建|workspace|open|enter|view|more|automation|test|manage|setting|config|search|create|new)',
        text,
        re.I,
    )
    return bool(text and actionable_class and actionable_text)


def locator_name_for_strategy(strategy):
    names = {
        'css': ['css', 'CSS', 'Css'],
        'xpath': ['XPath', 'xpath', 'XPATH'],
        'text': ['text', 'Text', 'TEXT'],
    }
    return names.get(str(strategy or '').lower(), [strategy])[0]


def get_locator_strategy(strategy):
    ensure_default_locator_strategies()
    candidates = {
        'css': ['css', 'CSS', 'Css'],
        'xpath': ['XPath', 'xpath', 'XPATH'],
        'text': ['text', 'Text', 'TEXT'],
    }.get(str(strategy or '').lower(), [strategy])
    found = LocatorStrategy.objects.filter(name__in=candidates).first()
    if found:
        return found
    return LocatorStrategy.objects.create(name=locator_name_for_strategy(strategy), description='Generated by page graph crawler')


def score_locator(locator):
    strategy = str(locator.get('strategy') or '').lower()
    value = str(locator.get('value') or '')
    if not value or not is_stable_locator_value(value):
        return 0
    if value in {'请输入', '请选择', 'input元素', 'button元素'}:
        return 20
    if strategy == 'test-id' or '[data-testid=' in value or '[data-test=' in value or '[data-cy=' in value:
        return 100
    if strategy in {'name', 'id'}:
        return 92
    if strategy == 'xpath' and ('form-item' in value or 'FormItem' in value or 'label' in value):
        return 88
    if strategy == 'id' or value.startswith('#'):
        return 90
    if strategy in {'placeholder', 'title'}:
        return 84
    if 'aria-label' in value or 'placeholder' in value or 'title=' in value:
        return 78
    if strategy == 'text':
        return 70
    if strategy == 'xpath' and 'normalize-space' in value:
        return 65
    if strategy == 'css':
        return 55
    return 40


def choose_best_locator(page, locators):
    checked = []
    for locator in sorted(locators, key=score_locator, reverse=True):
        strategy = locator.get('strategy')
        value = locator.get('value')
        if not value or not is_stable_locator_value(value):
            continue
        try:
            strategy_name = str(strategy or '').lower()
            if strategy_name == 'xpath':
                count = page.locator(f'xpath={value}').count()
            elif strategy_name == 'text':
                count = page.get_by_text(value, exact=True).count()
            elif strategy_name == 'id':
                count = page.locator(f'#{css_escape(value)}').count()
            elif strategy_name == 'name':
                count = page.locator(f'[name="{css_escape(value)}"]').count()
            elif strategy_name == 'placeholder':
                count = page.get_by_placeholder(value, exact=True).count()
            elif strategy_name == 'title':
                count = page.get_by_title(value).count()
            elif strategy_name == 'test-id':
                count = page.get_by_test_id(value).count()
            else:
                count = page.locator(value).count()
        except Exception:
            count = 0
        item = dict(locator)
        item['match_count'] = count
        item['is_unique'] = count == 1
        checked.append(item)
        if count == 1:
            return item, checked
    return (checked[0] if checked else {'strategy': 'xpath', 'value': '//*', 'match_count': 0, 'is_unique': False}), checked


def css_escape(value):
    return str(value or '').replace('\\', '\\\\').replace('"', '\\"')


def xpath_literal(value):
    text = str(value or '')
    if "'" not in text:
        return f"'{text}'"
    if '"' not in text:
        return f'"{text}"'
    return "concat(" + ", \"'\", ".join(f"'{part}'" for part in text.split("'")) + ")"


def is_dynamic_token(value):
    text = str(value or '').strip()
    if not text:
        return True
    if re.search(r'(^|[-_])(id[-_]?)?\d+([_-]\d+)+$', text, re.I):
        return True
    if re.search(r'^el-id-\d+-\d+$', text, re.I):
        return True
    normalized = re.sub(r'[^A-Za-z0-9_-]+', '', text)
    if DYNAMIC_TOKEN_RE.search(text) or DYNAMIC_TOKEN_RE.search(normalized):
        return True
    if len(normalized) >= 12:
        has_alpha = bool(re.search(r'[A-Za-z]', normalized))
        has_digit = bool(re.search(r'\d', normalized))
        has_semantic_word = bool(re.search(
            r'(test|qa|button|btn|input|menu|nav|user|name|password|login|search|submit|link|table|form)',
            normalized,
            re.I,
        ))
        if has_alpha and has_digit and not has_semantic_word:
            return True
    return False


def is_stable_attribute_value(value):
    return bool(str(value or '').strip()) and not is_dynamic_token(value)


def is_stable_locator_value(value):
    text = str(value or '').strip()
    if not text:
        return False
    if STRUCTURAL_LOCATOR_RE.search(text):
        return False
    quoted_values = re.findall(r'["\']([^"\']+)["\']', text)
    return not any(is_dynamic_token(item) for item in quoted_values)


def add_candidate(candidates, strategy, value):
    if is_stable_locator_value(value):
        candidates.append({'strategy': strategy, 'value': str(value).strip()})


def build_locator_candidates(item):
    tag = item.get('tag') or '*'
    text = compact_text(item.get('text'), 80)
    attrs = item.get('attributes') or {}
    candidates = []

    test_id = attrs.get('data-testid')
    if is_stable_attribute_value(test_id):
        add_candidate(candidates, 'test-id', test_id)

    for attr in ('data-test', 'data-cy', 'data-qa'):
        value = attrs.get(attr)
        if is_stable_attribute_value(value):
            add_candidate(candidates, 'CSS', f'{tag}[{attr}="{css_escape(value)}"]')

    name_value = attrs.get('name')
    if is_stable_attribute_value(name_value):
        add_candidate(candidates, 'name', name_value)
        add_candidate(candidates, 'CSS', f'{tag}[name="{css_escape(name_value)}"]')

    element_id = attrs.get('id')
    if is_stable_attribute_value(element_id):
        add_candidate(candidates, 'ID', element_id)
        add_candidate(candidates, 'CSS', f'#{css_escape(element_id)}')

    aria_label = attrs.get('aria-label')
    if is_stable_attribute_value(aria_label):
        add_candidate(candidates, 'CSS', f'{tag}[aria-label="{css_escape(aria_label)}"]')
        add_candidate(candidates, 'XPath', f'//{tag}[@aria-label={xpath_literal(aria_label)}]')

    placeholder = attrs.get('placeholder')
    if is_stable_attribute_value(placeholder):
        add_candidate(candidates, 'placeholder', placeholder)
        add_candidate(candidates, 'CSS', f'{tag}[placeholder="{css_escape(placeholder)}"]')
        add_candidate(candidates, 'XPath', f'//{tag}[@placeholder={xpath_literal(placeholder)}]')

    title = attrs.get('title')
    if is_stable_attribute_value(title):
        add_candidate(candidates, 'title', title)
        add_candidate(candidates, 'CSS', f'{tag}[title="{css_escape(title)}"]')

    field_label = attrs.get('data-page-graph-label')
    if is_stable_attribute_value(field_label):
        label_literal = xpath_literal(field_label)
        add_candidate(
            candidates,
            'XPath',
            "//*[contains(@class,'form-item') or contains(@class,'FormItem') or contains(@class,'ant-form-item') or contains(@class,'el-form-item')]"
            f"[.//*[normalize-space(.)={label_literal}]]//*[self::input or self::textarea or @role='combobox' or @contenteditable='true'][1]",
        )
        add_candidate(
            candidates,
            'XPath',
            f"//label[normalize-space(.)={label_literal}]/following::*[self::input or self::textarea or @role='combobox' or @contenteditable='true'][1]",
        )

    if text and is_stable_attribute_value(text):
        add_candidate(candidates, 'text', text)
        add_candidate(candidates, 'XPath', f'//{tag}[normalize-space(.)={xpath_literal(text)}]')
        add_candidate(candidates, 'XPath', f'//*[normalize-space(.)={xpath_literal(text)}]')

    class_name = attrs.get('class')
    stable_classes = [
        item for item in re.split(r'\s+', str(class_name or '').strip())
        if item and not VOLATILE_CLASS_RE.search(item) and is_stable_attribute_value(item)
    ][:2]
    if stable_classes:
        add_candidate(candidates, 'CSS', f'{tag}.' + '.'.join(css_escape(item) for item in stable_classes))

    dom_path = item.get('css_path')
    if dom_path:
        add_candidate(candidates, 'CSS', dom_path)
    xpath = item.get('xpath')
    if xpath:
        add_candidate(candidates, 'XPath', xpath)

    seen = set()
    unique_candidates = []
    for candidate in candidates:
        key = (candidate.get('strategy'), candidate.get('value'))
        if key not in seen:
            seen.add(key)
            unique_candidates.append(candidate)
    return unique_candidates


def dom_signature(item):
    attrs = item.get('attributes') or {}
    payload = '|'.join([
        item.get('tag') or '',
        item.get('role') or '',
        attrs.get('id') or '',
        attrs.get('name') or '',
        attrs.get('data-testid') or attrs.get('data-test') or attrs.get('data-cy') or '',
        compact_text(item.get('text'), 80),
    ])
    return hashlib.sha1(payload.encode('utf-8', errors='ignore')).hexdigest()


def page_extract_script():
    return r"""
() => {
  const visible = (el) => {
    const style = window.getComputedStyle(el);
    const rect = el.getBoundingClientRect();
    return style && style.visibility !== 'hidden' && style.display !== 'none' && rect.width > 0 && rect.height > 0;
  };
  const dynamicToken = (value) => {
    const text = String(value || '').trim();
    if (!text) return true;
    const normalized = text.replace(/[^A-Za-z0-9_-]+/g, '');
    if (/^\d+$|[0-9]{6,}|[a-f0-9]{8,}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|\b\d{10,13}\b|^[A-Za-z0-9_-]{12,}$/i.test(text)) return true;
    if (/^\d+$|[0-9]{6,}|[a-f0-9]{8,}|^[A-Za-z0-9_-]{12,}$/i.test(normalized)) return true;
    if (normalized.length >= 12 && /[A-Za-z]/.test(normalized) && /\d/.test(normalized) && !/(test|qa|button|btn|input|menu|nav|user|name|password|login|search|submit|link|table|form)/i.test(normalized)) return true;
    return false;
  };
  const stableValue = (value) => Boolean(String(value || '').trim()) && !dynamicToken(value);
  const stableClass = (value) => stableValue(value) && !/(active|selected|disabled|hover|focus|open|show|hide|enter|leave|transition|loading)/i.test(value);
  const cleanText = (value, limit = 160) => String(value || '').replace(/\s+/g, ' ').trim().slice(0, limit);
  const normalizedText = (value) => cleanText(value).toLowerCase().replace(/[\s_\-()[\]:]+/g, '');
  const usefulTitle = (value) => {
    const text = cleanText(value, 160);
    const normalized = text.replace(/[^A-Za-z0-9]+/g, '');
    const semanticIdentifier = /^[A-Za-z]+$/.test(normalized) && /[\s_-]/.test(text);
    return text.length >= 2 && text.length <= 120 && !/^[\d\W_]+$/.test(text) && (!dynamicToken(text) || semanticIdentifier);
  };
  const textOf = (el, limit = 160) => cleanText(
    el?.innerText || el?.textContent || el?.value || el?.getAttribute?.('aria-label') || el?.getAttribute?.('title') || el?.getAttribute?.('data-title') || '',
    limit
  );
  const closestInfo = (el) => {
    const selector = [
      'table', '[role="table"]', '[role="grid"]', '[role="row"]', '.ant-table', '.el-table',
      '.vxe-table', '[class*="table"]', '[class*="grid"]', '[class*="list"]', '[class*="record"]',
      '.ant-list', '.el-list', '.toolbar', '.ant-space', '.ant-btn-group', '.el-button-group',
      '[class*="toolbar"]', '[class*="action"]', '[class*="operation"]',
      'nav', 'aside', 'header', '[role="navigation"]', '[role="menu"]', '.menu', '[class*="menu"]'
    ].join(',');
    const container = el.closest(selector);
    if (!container) return { kind: '', class_name: '', role: '', tag: '' };
    const role = String(container.getAttribute('role') || '').toLowerCase();
    const className = String(container.className || '');
    const tag = container.tagName.toLowerCase();
    let kind = '';
    if (tag === 'table' || ['table', 'grid', 'row'].includes(role) || /(table|grid|vxe-table|el-table|ant-table)/i.test(className)) kind = 'table';
    else if (/(list|record|item-card|data-card)/i.test(className)) kind = 'list';
    else if (/(toolbar|action|operation|btn-group|button-group)/i.test(className)) kind = 'toolbar';
    else if (tag === 'nav' || tag === 'aside' || ['navigation', 'menu'].includes(role) || /menu|nav|sidebar/i.test(className)) kind = 'navigation';
    return { kind, class_name: className.slice(0, 200), role, tag };
  };
  const firstText = (selectors, limit = 160) => {
    for (const selector of selectors) {
      try {
        const found = Array.from(document.querySelectorAll(selector)).find((el) => visible(el) && usefulTitle(textOf(el, limit)));
        if (found) return textOf(found, limit);
      } catch (e) {}
    }
    return '';
  };
  const lastBreadcrumbPart = (value) => {
    const parts = cleanText(value, 240).split(/\s*(?:>|\/|»|›|\||-)\s*/).map((item) => cleanText(item, 80)).filter(Boolean);
    return parts.length ? parts[parts.length - 1] : cleanText(value, 120);
  };
  const splitIdentifierWords = (value) => cleanText(decodeURIComponent(String(value || '')), 120)
    .replace(/([a-z])([A-Z])/g, '$1 $2')
    .replace(/[_\-/]+/g, ' ');
  const urlBusinessHints = () => {
    const hints = [];
    const add = (value) => {
      const text = splitIdentifierWords(value);
      if (usefulTitle(text) && !hints.some((item) => normalizedText(item) === normalizedText(text))) hints.push(text);
    };
    try {
      const current = new URL(location.href);
      const meaningfulKeys = new Set(['pathid', 'path', 'route', 'routename', 'page', 'pagename', 'module', 'modulename', 'menu', 'menuname', 'title', 'name', 'navigationtype']);
      const ignoredKeys = new Set(['id', 'shellid', 'token', 'timestamp', 't', 'time', 'nonce', 'random']);
      const collectParams = (params) => {
        for (const [key, value] of params.entries()) {
          const normalizedKey = normalizedText(key);
          if (ignoredKeys.has(normalizedKey)) continue;
          if (!meaningfulKeys.has(normalizedKey) && normalizedKey.endsWith('id')) continue;
          add(value);
        }
      };
      collectParams(current.searchParams);
      const hash = current.hash.replace(/^#/, '');
      if (hash) {
        const [hashPath, hashQuery] = hash.split('?');
        hashPath.split('/').filter(Boolean).slice(-2).forEach(add);
        if (hashQuery) collectParams(new URLSearchParams(hashQuery));
      }
    } catch (e) {}
    return hints.slice(0, 5);
  };
  const semanticTitleFrom = (documentTitle, headingText, breadcrumbText, activeNavigationText, hints) => {
    const candidates = [headingText, lastBreadcrumbPart(breadcrumbText), activeNavigationText, ...hints];
    for (const candidate of candidates) {
      const text = cleanText(candidate, 120);
      if (usefulTitle(text) && normalizedText(text) !== normalizedText(documentTitle)) return text;
    }
    return cleanText(documentTitle, 300);
  };
  const visibleModal = () => {
    const selectors = [
      '.el-dialog', '.ant-modal', '.ant-drawer',
      '.plt-dialog', '[role="dialog"]', '[aria-modal="true"]',
      '[class*="modal"]', '[class*="dialog"]', '[class*="drawer"]'
    ];
    for (const selector of selectors) {
      try {
        const found = Array.from(document.querySelectorAll(selector)).reverse().find(visible);
        if (found) return found;
      } catch (e) {}
    }
    return null;
  };
  const modalTitleFrom = (modal) => {
    if (!modal) return '';
    const selectors = [
      '.el-dialog__title', '.ant-modal-title', '.ant-drawer-title',
      '.dialog-title', '.modal-title', '.plt-dialog-title',
      '[class*="title"]', '[role="heading"]', 'h1', 'h2', 'h3'
    ];
    for (const selector of selectors) {
      try {
        const found = Array.from(modal.querySelectorAll(selector)).find((el) => visible(el) && usefulTitle(textOf(el, 120)));
        if (found) return textOf(found, 120);
      } catch (e) {}
    }
    const labelledBy = modal.getAttribute('aria-labelledby');
    if (labelledBy) {
      const label = document.getElementById(labelledBy);
      if (label && usefulTitle(textOf(label, 120))) return textOf(label, 120);
    }
    return '';
  };
  const labelForControl = (el) => {
    const id = el.getAttribute('id');
    if (id) {
      try {
        const label = document.querySelector(`label[for="${CSS.escape(id)}"]`);
        if (label && visible(label)) return textOf(label, 120);
      } catch (e) {}
    }
    const wrapper = el.closest('.el-form-item,.ant-form-item,.form-item,[class*="form-item"],[class*="FormItem"]');
    if (wrapper) {
      const candidates = ['.el-form-item__label', '.ant-form-item-label', 'label', '[class*="label"]'];
      for (const selector of candidates) {
        try {
          const label = Array.from(wrapper.querySelectorAll(selector)).find((item) => visible(item) && usefulTitle(textOf(item, 120)));
          if (label) return textOf(label, 120).replace(/[:：*]+$/g, '');
        } catch (e) {}
      }
    }
    const ariaLabel = el.getAttribute('aria-label') || el.getAttribute('placeholder') || el.getAttribute('title') || '';
    return cleanText(ariaLabel, 120);
  };
  const attrs = (el) => {
    const keys = ['id','class','name','type','placeholder','aria-label','title','role','href','target','tabindex','data-testid','data-test','data-cy','data-qa','data-url','data-path','data-route','data-menu-id'];
    const result = {};
    for (const key of keys) {
      const value = el.getAttribute(key);
      if (value) result[key] = value;
    }
    const tag = el.tagName.toLowerCase();
    if (['input', 'textarea', 'select'].includes(tag) || ['combobox', 'textbox', 'spinbutton'].includes(String(el.getAttribute('role') || '').toLowerCase())) {
      const label = labelForControl(el);
      if (label) result['data-page-graph-label'] = label;
    }
    if (clickableCandidate(el)) result['data-page-graph-clickable'] = 'true';
    return result;
  };
  const classLooksActionable = (el) => /(workspace|workbench|module|app|card|tile|entry|menu|nav|link|item|tab|route|portal|shortcut|quick)/i.test(el.className || '');
  const textLooksActionable = (value) => /(访问|进入|打开|查看|详情|更多|工作区|自动化|测试|管理|中心|列表|配置|设置|查询|搜索|新增|新建|创建|workspace|open|enter|view|more|automation|test|manage|setting|config|search|create|new)/i.test(value || '');
  const functionEntryText = (value) => /(workspace|automation|test|manage|setting|config|report|search|module|app|menu|create|new|add|import|export|publish|dataset|workflow)/i.test(value || '');
  const recordActionText = (value) => /^(detail|view|edit|modify|process|handle|approve|open|enter|more)$/i.test(cleanText(value || '', 80));
  const inDataRecordContainer = (el) => {
    const info = closestInfo(el);
    if (info.kind === 'navigation' || info.kind === 'toolbar') return false;
    return ['table', 'list'].includes(info.kind) || /(table|grid|list|record|row|cell|item-card|data-card|vxe-table|el-table|ant-table)/i.test(String(el.className || '') + ' ' + info.class_name);
  };
  const clickableCandidate = (el) => {
    if (!visible(el)) return false;
    const tag = el.tagName.toLowerCase();
    const role = String(el.getAttribute('role') || '').toLowerCase();
    const candidateText = textOf(el, 120);
    if (inDataRecordContainer(el) && recordActionText(candidateText) && !functionEntryText(candidateText)) return false;
    if (['a', 'button', 'input', 'textarea', 'select'].includes(tag)) return true;
    if (['button', 'link', 'menuitem', 'tab', 'treeitem', 'option'].includes(role)) return true;
    if (el.getAttribute('onclick')) return true;
    const tabIndex = el.getAttribute('tabindex');
    if (tabIndex !== null && tabIndex !== '-1') return true;
    const text = textOf(el, 120);
    if (!text || text.length > 120) return false;
    const style = window.getComputedStyle(el);
    if (style.cursor === 'pointer' && textLooksActionable(text)) return true;
    if (classLooksActionable(el) && textLooksActionable(text)) return true;
    if ((el.getAttribute('data-testid') || el.getAttribute('data-test') || el.getAttribute('data-cy')) && textLooksActionable(text)) return true;
    return false;
  };
  const cssPath = (el) => {
    const parts = [];
    let current = el;
    while (current && current.nodeType === 1 && current !== document.body && parts.length < 6) {
      let part = current.tagName.toLowerCase();
      const testId = current.getAttribute('data-testid') || current.getAttribute('data-test') || current.getAttribute('data-cy');
      if (testId) {
        part += `[${current.getAttribute('data-testid') ? 'data-testid' : current.getAttribute('data-test') ? 'data-test' : 'data-cy'}="${CSS.escape(testId)}"]`;
        parts.unshift(part);
        break;
      }
      if (stableValue(current.id)) {
        part += `#${CSS.escape(current.id)}`;
        parts.unshift(part);
        break;
      }
      const name = current.getAttribute('name');
      if (stableValue(name)) {
        part += `[name="${CSS.escape(name)}"]`;
        parts.unshift(part);
        break;
      }
      const stableClasses = Array.from(current.classList || []).filter(stableClass).slice(0, 2);
      if (stableClasses.length) {
        part += stableClasses.map((item) => `.${CSS.escape(item)}`).join('');
        parts.unshift(part);
        break;
      }
      const siblings = Array.from(current.parentElement ? current.parentElement.children : []);
      const sameTag = siblings.filter((node) => node.tagName === current.tagName);
      if (sameTag.length > 1) part += `:nth-of-type(${sameTag.indexOf(current) + 1})`;
      parts.unshift(part);
      current = current.parentElement;
    }
    return parts.join(' > ');
  };
  const xpath = (el) => {
    const parts = [];
    let current = el;
    while (current && current.nodeType === 1 && current !== document.body && parts.length < 6) {
      const tag = current.tagName.toLowerCase();
      const siblings = Array.from(current.parentElement ? current.parentElement.children : []).filter((node) => node.tagName === current.tagName);
      const index = siblings.length > 1 ? `[${siblings.indexOf(current) + 1}]` : '';
      parts.unshift(`${tag}${index}`);
      current = current.parentElement;
    }
    return '//' + parts.join('/');
  };
  const candidateElements = Array.from(new Set([
    ...Array.from(document.querySelectorAll('__INTERACTIVE_SELECTOR__')),
    ...Array.from(document.querySelectorAll('label,.el-form-item__label,.ant-form-item-label,[class*="form-item"],[class*="FormItem"],[class*="label"]')),
    ...Array.from(document.querySelectorAll('div,span,li,section,article')).filter(clickableCandidate)
  ]));
  const elements = candidateElements
    .filter((el) => visible(el) && (clickableCandidate(el) || labelForControl(el) || usefulTitle(textOf(el, 120))))
    .slice(0, 250)
    .map((el) => {
      const rect = el.getBoundingClientRect();
      const text = (el.innerText || el.value || el.getAttribute('aria-label') || el.getAttribute('placeholder') || el.getAttribute('title') || '').trim().replace(/\s+/g, ' ');
      return {
        tag: el.tagName.toLowerCase(),
        role: el.getAttribute('role') || '',
        text,
        attributes: attrs(el),
        container: closestInfo(el),
        css_path: cssPath(el),
        xpath: xpath(el),
        bounds: { x: Math.round(rect.x), y: Math.round(rect.y), width: Math.round(rect.width), height: Math.round(rect.height) }
      };
    });
  const links = Array.from(document.querySelectorAll('a[href]'))
    .filter(visible)
    .map((el) => ({ href: el.href, text: (el.innerText || el.getAttribute('aria-label') || el.title || '').trim().replace(/\s+/g, ' ') }))
    .slice(0, 200);
  const documentTitle = cleanText(document.title || '', 300);
  const headingText = firstText([
    'h1', 'h2', '.page-title', '.page-header-title', '.page-name',
    '[class*="page-title"]', '[class*="PageTitle"]', '[data-testid*="title"]',
    '[data-test*="title"]', '[aria-level="1"]', '[aria-level="2"]'
  ]);
  const breadcrumbText = firstText([
    '.breadcrumb', '.breadcrumbs', '.el-breadcrumb', '.ant-breadcrumb',
    '[class*="breadcrumb"]', '[class*="Breadcrumb"]', '[aria-label*="breadcrumb" i]'
  ], 240);
  const activeNavigationText = firstText([
    '.el-menu-item.is-active', '.ant-menu-item-selected', '.router-link-active',
    '[aria-current="page"]', '[role="menuitem"][aria-selected="true"]',
    '[role="tab"][aria-selected="true"]', '.is-active', '.active', '.selected'
  ]);
  const modal = visibleModal();
  const modalTitle = modalTitleFrom(modal);
  const urlHints = urlBusinessHints();
  const semanticTitle = modalTitle || semanticTitleFrom(documentTitle, headingText, breadcrumbText, activeNavigationText, urlHints);
  return {
    title: documentTitle,
    document_title: documentTitle,
    semantic_title: semanticTitle,
    heading_text: headingText,
    breadcrumb_text: breadcrumbText,
    active_navigation_text: activeNavigationText,
    modal_title: modalTitle,
    url_hints: urlHints,
    url: location.href,
    body_text: (document.body ? document.body.innerText : '').replace(/\s+/g, ' ').trim().slice(0, 5000),
    elements,
    links
  };
}
""".replace('__INTERACTIVE_SELECTOR__', INTERACTIVE_SELECTOR.replace('\\', '\\\\').replace("'", "\\'"))


def build_crawl_options(data, project):
    start_url = normalize_url(data.get('start_url') or project.base_url)
    crawl_mode = str(data.get('crawl_mode') or data.get('mode_type') or 'smart').strip().lower()
    if crawl_mode not in {'smart', 'menu_driven'}:
        crawl_mode = 'smart'
    return CrawlOptions(
        start_url=start_url,
        login_url=normalize_url(data.get('login_url') or data.get('start_url') or project.base_url),
        extra_start_urls=normalize_extra_start_urls(data.get('extra_start_urls') or data.get('seed_urls') or data.get('entry_urls')),
        username=str(data.get('username') or ''),
        password=str(data.get('password') or ''),
        username_selector=str(data.get('username_selector') or ''),
        password_selector=str(data.get('password_selector') or ''),
        submit_selector=str(data.get('submit_selector') or ''),
        max_pages=max(1, min(int(data.get('max_pages') or 30), 1000)),
        max_depth=max(1, min(int(data.get('max_depth') or 3), 10)),
        max_actions=max(1, min(int(data.get('max_actions') or 1000), 10000)),
        max_actions_per_page=max(1, min(int(data.get('max_actions_per_page') or 80), 300)),
        timeout_minutes=max(1, min(int(data.get('timeout_minutes') or 180), 1440)),
        retry_count=max(0, min(int(data.get('retry_count') or 1), 5)),
        allow_destructive_actions=normalize_bool(data.get('allow_destructive_actions'), False),
        headless=normalize_bool(data.get('headless'), True),
        sync_elements=normalize_bool(data.get('sync_elements'), False),
        max_states_per_route=max(5, min(int(data.get('max_states_per_route') or 40), 500)),
        max_repeated_trigger_per_route=max(2, min(int(data.get('max_repeated_trigger_per_route') or 8), 100)),
        max_same_url_visits=max(10, min(int(data.get('max_same_url_visits') or 80), 1000)),
        action_blacklist_keywords=normalize_text_list(data.get('action_blacklist_keywords') or data.get('blocked_action_keywords')),
        blocked_route_patterns=normalize_text_list(data.get('blocked_route_patterns') or data.get('route_blacklist_patterns')),
        allowed_route_patterns=normalize_text_list(data.get('allowed_route_patterns') or data.get('route_whitelist_patterns')),
        rediscover_clicked_actions_on_resume=normalize_bool(data.get('rediscover_clicked_actions_on_resume'), False),
        crawl_mode=crawl_mode,
        menu_container_selector=str(data.get('menu_container_selector') or '').strip(),
        menu_max_items=max(10, min(int(data.get('menu_max_items') or 300), 1000)),
    )


def normalize_bool(value, default=False):
    if value is None:
        return bool(default)
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in {'1', 'true', 'yes', 'y', 'on'}:
        return True
    if text in {'0', 'false', 'no', 'n', 'off', ''}:
        return False
    return bool(default)


def normalize_text_list(value):
    if not value:
        return ()
    if isinstance(value, str):
        raw_items = re.split(r'[\r\n,]+', value)
    elif isinstance(value, (list, tuple, set)):
        raw_items = value
    else:
        raw_items = [value]
    items = []
    seen = set()
    for item in raw_items:
        text = compact_text(item, 200)
        if not text:
            continue
        key = text.lower()
        if key in seen:
            continue
        seen.add(key)
        items.append(text)
    return tuple(items)


def normalize_extra_start_urls(value):
    if not value:
        return ()
    if isinstance(value, str):
        raw_items = re.split(r'[\r\n,]+', value)
    elif isinstance(value, (list, tuple, set)):
        raw_items = value
    else:
        raw_items = [value]
    urls = []
    seen = set()
    for item in raw_items:
        url = normalize_url(item)
        if url and url not in seen:
            seen.add(url)
            urls.append(url)
    return tuple(urls)


def crawl_config_from_options(options):
    return {
        'max_pages': options.max_pages,
        'max_depth': options.max_depth,
        'max_actions': options.max_actions,
        'max_actions_per_page': options.max_actions_per_page,
        'timeout_minutes': options.timeout_minutes,
        'retry_count': options.retry_count,
        'allow_destructive_actions': options.allow_destructive_actions,
        'headless': options.headless,
        'sync_elements': options.sync_elements,
        'max_states_per_route': options.max_states_per_route,
        'max_repeated_trigger_per_route': options.max_repeated_trigger_per_route,
        'max_same_url_visits': options.max_same_url_visits,
        'action_blacklist_keywords': list(options.action_blacklist_keywords or ()),
        'blocked_route_patterns': list(options.blocked_route_patterns or ()),
        'allowed_route_patterns': list(options.allowed_route_patterns or ()),
        'rediscover_clicked_actions_on_resume': bool(options.rediscover_clicked_actions_on_resume),
        'crawl_mode': options.crawl_mode,
        'menu_container_selector': options.menu_container_selector,
        'menu_max_items': options.menu_max_items,
        'extra_start_urls': list(options.extra_start_urls or ()),
        'username_selector': options.username_selector,
        'password_selector': options.password_selector,
        'submit_selector': options.submit_selector,
        'username': options.username,
        'password': options.password,
        'has_username': bool(options.username),
        'has_password': bool(options.password),
    }


def create_page_graph(project, user, data):
    graph, options = prepare_page_graph(project, user, data)
    run_graph_crawl(graph.id, options)
    return graph


def start_page_graph_crawl(project, user, data):
    close_old_connections()
    graph, options = prepare_page_graph(project, user, data)
    PAGE_GRAPH_EXECUTOR.submit(run_graph_crawl, graph.id, options)
    return graph


def resume_page_graph_crawl(graph, data=None):
    payload = dict(graph.crawl_config or {})
    payload.update(data or {})
    preserve_saved_credentials(payload, graph.crawl_config or {})
    payload.setdefault('start_url', graph.start_url)
    payload.setdefault('login_url', graph.login_url or graph.start_url)
    options = build_crawl_options(payload, graph.project)
    coverage_status = str((graph.progress or {}).get('coverage_status') or (graph.summary or {}).get('coverage', {}).get('coverage_status') or '')
    pending_state_count = int((graph.progress or {}).get('pending_state_count') or (graph.progress or {}).get('queued_count') or 0)
    can_resume_completed = graph.status == 'completed' and (
        coverage_status in {'limited', 'incomplete', 'explored'} or pending_state_count > 0 or has_new_resume_seed(graph, options)
    )
    if graph.status not in {'failed', 'timeout', 'paused', 'cancelled'} and not can_resume_completed:
        raise ValueError('只有失败、超时、已暂停、已取消、覆盖未完成，或提交了新入口 URL 的页面图谱可以继续爬取')
    update_graph_status(
        graph.id,
        status='pending',
        error_message='',
        completed_at=None,
        progress=initial_graph_progress(options),
        crawl_state={
            **dict(graph.crawl_state or {}),
            'current_run_id': '',
            'resume_pending': True,
            'resume_requested_at': timezone.now().isoformat(),
        },
        crawl_config=crawl_config_from_options(options),
        start_url=options.start_url,
        login_url=options.login_url,
    )
    PAGE_GRAPH_EXECUTOR.submit(run_graph_crawl, graph.id, options, True)
    return graph


def prepare_page_graph(project, user, data):
    options = build_crawl_options(data, project)
    graph = UIPageGraph.objects.create(
        project=project,
        name=str(data.get('name') or f'{project.name} 页面图谱 {datetime.now().strftime("%Y%m%d%H%M")}')[:200],
        start_url=options.start_url,
        login_url=options.login_url,
        crawl_config=crawl_config_from_options(options),
        progress=initial_graph_progress(options),
        crawl_state={},
        created_by=user,
    )
    return graph, options


def preserve_saved_credentials(payload, saved_config):
    if not str(payload.get('username') or '').strip() and saved_config.get('username'):
        payload['username'] = saved_config.get('username')
    if not str(payload.get('password') or '').strip() and saved_config.get('password'):
        payload['password'] = saved_config.get('password')


def has_new_resume_seed(graph, options):
    existing_keys = set(
        UIPageNode.objects.filter(graph=graph)
        .values_list('route_key', flat=True)
    )
    existing_urls = set(
        UIPageNode.objects.filter(graph=graph)
        .values_list('url', flat=True)
    )
    base_url = graph.project.base_url if graph.project else options.start_url
    for url in [options.start_url, *(options.extra_start_urls or ())]:
        normalized = normalize_url(url)
        if not normalized:
            continue
        if base_url and not same_origin(normalized, base_url):
            continue
        if normalized not in existing_urls and route_key_for_url(normalized) not in existing_keys:
            return True
    return False


def run_graph_crawl(graph_id, options, resume=False):
    close_old_connections()
    graph = UIPageGraph.objects.select_related('project').get(id=graph_id)
    if graph.status == 'paused':
        return
    if graph.status == 'cancelled':
        return
    started_at = timezone.now()
    run_id = uuid4().hex
    initial_progress = initial_graph_progress(options, started_at=started_at)
    initial_progress['run_id'] = run_id
    crawl_state = dict(graph.crawl_state or {})
    crawl_state.update({
        'current_run_id': run_id,
        'run_started_at': started_at.isoformat(),
        'resume': bool(resume),
    })
    update_graph_status(
        graph_id,
        status='running',
        started_at=started_at,
        heartbeat_at=started_at,
        completed_at=None,
        error_message='',
        progress=initial_progress,
        crawl_state=crawl_state,
    )
    graph.started_at = started_at
    graph.heartbeat_at = started_at
    graph.completed_at = None

    try:
        summary = crawl_project_graph(graph, options, resume=resume, run_id=run_id)
        ensure_graph_active(graph_id, run_id)
        completed_at = timezone.now()
        update_graph_status(
            graph_id,
            status='completed',
            summary=summary,
            completed_at=completed_at,
            heartbeat_at=completed_at,
            progress=final_graph_progress(graph_id, options, status='completed', summary=summary),
        )
    except Exception as exc:
        if isinstance(exc, PageGraphCrawlSuperseded):
            logger.info('UI page graph crawl superseded for graph %s run %s', graph_id, run_id)
            return
        if not graph_run_is_current(graph_id, run_id):
            logger.info('UI page graph crawl result ignored for graph %s stale run %s', graph_id, run_id)
            return
        if isinstance(exc, PageGraphCrawlPaused):
            logger.info('UI page graph crawl paused for graph %s', graph_id)
            status = 'paused'
        elif isinstance(exc, PageGraphCrawlCancelled):
            logger.info('UI page graph crawl cancelled for graph %s', graph_id)
            status = 'cancelled'
        elif isinstance(exc, PageGraphCrawlTimeout):
            logger.exception('UI page graph crawl timed out for graph %s', graph_id)
            status = 'timeout'
        else:
            logger.exception('UI page graph crawl failed for graph %s', graph_id)
            status = 'failed'
        completed_at = timezone.now()
        failure_progress = final_graph_progress(graph_id, options, status=status, error_message=str(exc))
        failure_summary = build_existing_crawl_summary(
            UIPageGraph.objects.get(id=graph_id),
            options,
            coverage={
                key: failure_progress.get(key)
                for key in (
                    'coverage_status',
                    'coverage_message',
                    'termination_reason',
                    'discovered_state_count',
                    'visited_state_count',
                    'pending_state_count',
                    'queued_count',
                    'visited_count',
                    'max_pages_reached',
                    'max_actions_reached',
                    'loop_guard_skipped_count',
                    'loop_guard_reason',
                )
                if key in failure_progress
            },
        )
        update_graph_status(
            graph_id,
            status=status,
            summary=failure_summary,
            error_message=str(exc),
            completed_at=completed_at,
            heartbeat_at=completed_at,
            progress=final_graph_progress(graph_id, options, status=status, summary=failure_summary, error_message=str(exc)),
        )
        if not isinstance(exc, (PageGraphCrawlCancelled, PageGraphCrawlPaused)):
            raise
    finally:
        close_old_connections()


def crawl_project_graph(graph, options, resume=False, run_id=None):
    os.environ.setdefault('CRAWL4_AI_BASE_DIRECTORY', os.path.abspath(os.path.join(os.getcwd(), 'tmp', 'crawl4ai_home')))
    try:
        import crawl4ai  # noqa: F401
        from crawl4ai import AsyncWebCrawler, BrowserConfig, CrawlerRunConfig
        patch_crawl4ai_spa_shell_antibot()
    except ImportError as exc:
        raise RuntimeError('页面图谱爬取需要安装 crawl4ai：python -m pip install crawl4ai') from exc

    return run_crawl4ai_project_graph(graph, options, AsyncWebCrawler, BrowserConfig, CrawlerRunConfig, resume=resume, run_id=run_id)


def patch_crawl4ai_spa_shell_antibot():
    try:
        import crawl4ai.async_webcrawler as async_webcrawler
    except Exception:
        return
    original = getattr(async_webcrawler, 'is_blocked', None)
    if not callable(original) or getattr(original, '_page_graph_spa_patch', False):
        return

    def page_graph_is_blocked(status_code, html, error_message=None):
        blocked, reason = original(status_code, html, error_message)
        normalized_reason = str(reason or '').lower()
        structural_spa_shell = all(
            term in normalized_reason
            for term in ('minimal_text', 'no_content_elements', 'script_heavy_shell')
        )
        if blocked and structural_spa_shell:
            return False, ''
        return blocked, reason

    page_graph_is_blocked._page_graph_spa_patch = True
    async_webcrawler.is_blocked = page_graph_is_blocked


def install_page_graph_crawl4ai_hooks(crawler):
    strategy = getattr(crawler, 'crawler_strategy', None)
    set_hook = getattr(strategy, 'set_hook', None)
    if not callable(set_hook):
        return

    async def on_page_context_created(page, context=None, config=None, **kwargs):
        if getattr(page, '_page_graph_plugin_route_installed', False):
            return page
        try:
            async def fulfill_json(route, payload):
                await route.fulfill(
                    status=200,
                    content_type='application/json',
                    body=json.dumps(payload),
                )

            await page.route(
                '**/api/dms-security-server/sys/plugin/component/queryInitPluginComponents**',
                lambda route: fulfill_json(route, {'code': 200, 'success': True, 'data': []}),
            )
            await page.route(
                '**/api/dms-login-server/user/getRedirectLoginUrl**',
                lambda route: fulfill_json(route, {'code': 200, 'success': True, 'data': None}),
            )
            await page.route(
                '**/api/dms-security-server/login-theme**',
                lambda route: fulfill_json(route, {'code': 200, 'success': True, 'data': {}}),
            )
            page._page_graph_plugin_route_installed = True
        except Exception:
            logger.exception('Failed to install page graph plugin init route fallback')
        return page

    try:
        set_hook('on_page_context_created', on_page_context_created)
    except Exception:
        logger.exception('Failed to set page graph crawl4ai hooks')


def run_crawl4ai_project_graph(graph, options, AsyncWebCrawler, BrowserConfig, CrawlerRunConfig, resume=False, run_id=None):
    import asyncio

    return asyncio.run(
        crawl_project_graph_async(
            graph,
            options,
            AsyncWebCrawler,
            BrowserConfig,
            CrawlerRunConfig,
            resume=resume,
            run_id=run_id,
        )
    )


async def run_login_with_heartbeat(crawler, CrawlerRunConfig, graph, options, session_id, base_url, db, run_id=None):
    import asyncio

    login_started_at = timezone.now()
    login_timeout_seconds = login_timeout_seconds_for_options(options)
    task = asyncio.create_task(
        crawl4ai_login_and_snapshot(
            crawler,
            CrawlerRunConfig,
            options,
            session_id,
            base_url,
        )
    )
    while not task.done():
        try:
            db(ensure_graph_active, graph.id, run_id)
        except (PageGraphCrawlCancelled, PageGraphCrawlPaused):
            task.cancel()
            raise
        elapsed_seconds = int((timezone.now() - login_started_at).total_seconds())
        if elapsed_seconds >= login_timeout_seconds:
            message = f'页面图谱登录阶段超过 {login_timeout_seconds} 秒未完成，已自动终止，请检查登录地址、账号密码或登录按钮选择器'
            task.cancel()
            db(
                update_graph_progress,
                graph.id,
                stage='login',
                current_url=options.login_url or options.start_url,
                login_elapsed_seconds=elapsed_seconds,
                login_timeout_seconds=login_timeout_seconds,
                error_message=message,
                run_id_guard=run_id,
            )
            raise PageGraphCrawlTimeout(message)
        db(
            update_graph_progress,
            graph.id,
            stage='login',
            current_url=options.login_url or options.start_url,
            login_elapsed_seconds=elapsed_seconds,
            login_timeout_seconds=login_timeout_seconds,
            run_id_guard=run_id,
        )
        wait_seconds = max(1, min(PAGE_GRAPH_LOGIN_HEARTBEAT_SECONDS, login_timeout_seconds - elapsed_seconds))
        done, _ = await asyncio.wait({task}, timeout=wait_seconds)
        if done:
            break
    try:
        return await task
    except asyncio.CancelledError as exc:
        raise PageGraphCrawlTimeout('页面图谱登录阶段已被取消') from exc


async def crawl_project_graph_async(graph, options, AsyncWebCrawler, BrowserConfig, CrawlerRunConfig, resume=False, run_id=None):
    project = graph.project
    base_url = normalize_url(project.base_url or options.start_url)
    visited = set()
    queued = set()
    queue = deque()
    nodes_by_key = {}
    clicked_actions = set()
    extracted_elements = 0
    synced_elements = 0
    failed_actions = 0
    loop_guard_skipped_count = 0
    loop_guard_reason = ''
    route_state_counts = Counter()
    route_trigger_counts = defaultdict(Counter)
    same_url_visit_counts = Counter()
    started_at = graph.started_at or timezone.now()
    current_depth = 0

    browser_config = BrowserConfig(headless=options.headless, verbose=False)
    session_id = f'page-graph-{graph.id}-{uuid4().hex[:8]}'
    with DbThreadRunner() as db:
        async with AsyncWebCrawler(config=browser_config) as crawler:
            install_page_graph_crawl4ai_hooks(crawler)
            db(update_graph_progress, graph.id, stage='login', current_url=options.login_url or options.start_url, run_id_guard=run_id)
            entry_snapshot = await run_login_with_heartbeat(
                crawler,
                CrawlerRunConfig,
                graph,
                options,
                session_id,
                base_url,
                db,
                run_id,
            )
            entry_url = normalize_url(entry_snapshot.get('url') or options.start_url)
            entry_key = state_key_for_snapshot(entry_snapshot)
            entry_snapshot['state_key'] = entry_key
            db(
                update_graph_progress,
                graph.id,
                stage='seeding',
                current_url=entry_url,
                login_completed_at=timezone.now().isoformat(),
                run_id_guard=run_id,
            )
            configured_seed_queue = await build_seed_queue(
                crawler,
                CrawlerRunConfig,
                options,
                session_id,
                base_url,
                entry_snapshot,
            )
            seed_queue = []
            menu_coverage = {}
            if options.crawl_mode == 'menu_driven':
                menu_source_snapshot = configured_seed_queue[0][0] if configured_seed_queue else entry_snapshot
                menu_source_url = normalize_url(menu_source_snapshot.get('url') or entry_url)
                db(
                    update_graph_progress,
                    graph.id,
                    stage='discovering_menus',
                    current_url=menu_source_url,
                    run_id_guard=run_id,
                )
                menu_seed_queue, menu_coverage = await build_menu_seed_queue(
                    crawler,
                    CrawlerRunConfig,
                    options,
                    session_id,
                    base_url,
                    menu_source_snapshot,
                    graph.id,
                    db,
                    run_id,
                )
                seed_queue.extend(menu_seed_queue)
            existing_seed_keys = {item[0].get('state_key') or state_key_for_snapshot(item[0]) for item in seed_queue}
            for item in configured_seed_queue:
                seed_key = item[0].get('state_key') or state_key_for_snapshot(item[0])
                if seed_key in existing_seed_keys:
                    continue
                existing_seed_keys.add(seed_key)
                seed_queue.append(item)
            seed_failures = entry_snapshot.get('_seed_failures') or []
            if seed_failures:
                db(
                    update_graph_progress,
                    graph.id,
                    stage='seeding',
                    seed_failed_urls=seed_failures,
                    seed_failed_count=len(seed_failures),
                    run_id_guard=run_id,
                    last_error='部分入口未能到达配置路由，请检查起始地址、附加入口或系统权限',
                )
            configured_seed_count = len([url for url in [options.start_url, *(options.extra_start_urls or ())] if normalize_url(url)])
            valid_configured_seed_count = len([
                item for item in seed_queue
                if item[0].get('_configured_seed') and route_matches_configured_entry(
                    normalize_url(item[0].get('url') or ''),
                    normalize_url(item[0].get('seed_url') or ''),
                )
            ])
            if configured_seed_count and valid_configured_seed_count <= 0:
                raise ValueError(
                    '起始地址和附加入口都未能进入配置路由，已停止爬取。'
                    f'失败入口: {json.dumps(seed_failures, ensure_ascii=False)[:1000]}'
                )
            if resume:
                db(
                    update_graph_progress,
                    graph.id,
                    stage='resuming',
                    current_url=entry_url,
                    run_id_guard=run_id,
                    message='正在恢复未完成队列',
                )
                existing_queue, existing_clicked = await rebuild_resume_queue(
                    graph,
                    CrawlerRunConfig,
                    crawler,
                    session_id,
                    options,
                    base_url,
                    db,
                )
                if not options.rediscover_clicked_actions_on_resume:
                    clicked_actions.update(existing_clicked)
                for item in existing_queue:
                    queued.add(item[0].get('state_key') or state_key_for_snapshot(item[0]))
                    queue.append(item)
                for item in seed_queue:
                    seed_key = item[0].get('state_key') or state_key_for_snapshot(item[0])
                    if seed_key not in queued:
                        queued.add(seed_key)
                        queue.append(item)
                if not queue:
                    queued.add(entry_key)
                    queue.append((entry_snapshot, 0, None, [], entry_url))
            else:
                for item in seed_queue:
                    seed_key = item[0].get('state_key') or state_key_for_snapshot(item[0])
                    if seed_key not in queued:
                        queued.add(seed_key)
                        queue.append(item)
                if not queue:
                    queued.add(entry_key)
                    queue.append((entry_snapshot, 0, None, [], entry_url))
            pending_keys = queued - visited
            initial_coverage = build_coverage_snapshot(
                queued,
                visited,
                pending_keys,
                len(clicked_actions),
                failed_actions,
                options,
                status='running',
                loop_guard_skipped_count=loop_guard_skipped_count,
                loop_guard_reason=loop_guard_reason,
            )
            initial_coverage = merge_menu_coverage_into_coverage(initial_coverage, menu_coverage)
            db(
                persist_graph_queue_state,
                graph.id,
                queued,
                visited,
                queue,
                clicked_actions,
                current_depth,
                initial_coverage,
                loop_guard_skipped_count,
                loop_guard_reason,
                run_id,
            )

            while queue and len(visited) < options.max_pages:
                db(ensure_graph_active, graph.id, run_id)
                ensure_graph_not_timed_out(started_at, options)
                snapshot, depth, source_edge, action_path, action_entry_url = queue.popleft()
                current_depth = depth
                current_url = normalize_url(snapshot.get('url') or '')
                snapshot['action_path'] = action_path or []
                current_key = state_key_for_snapshot(snapshot)
                snapshot['state_key'] = current_key
                snapshot['depth'] = depth
                if current_key in visited or not same_origin(current_url, base_url):
                    continue
                visited.add(current_key)
                current_route_key = route_key_for_url(current_url)
                route_state_counts[current_route_key] += 1
                same_url_visit_counts[current_url] += 1
                pending_keys = queued - visited
                running_coverage = build_coverage_snapshot(
                    queued,
                    visited,
                    pending_keys,
                    len(clicked_actions),
                    failed_actions,
                    options,
                    status='running',
                    loop_guard_skipped_count=loop_guard_skipped_count,
                    loop_guard_reason=loop_guard_reason,
                )
                db(
                    update_graph_progress,
                    graph.id,
                    stage='crawling',
                    current_url=current_url,
                    visited_count=len(visited),
                    queued_count=len(pending_keys),
                    discovered_state_count=len(queued),
                    visited_state_count=len(visited),
                    pending_state_count=len(pending_keys),
                    clicked_count=len(clicked_actions),
                    failed_action_count=failed_actions,
                    element_count=extracted_elements,
                    synced_element_count=synced_elements,
                    coverage_status=running_coverage['coverage_status'],
                    coverage_message=running_coverage['coverage_message'],
                    termination_reason=running_coverage['termination_reason'],
                    max_pages_reached=running_coverage['max_pages_reached'],
                    max_actions_reached=running_coverage['max_actions_reached'],
                    loop_guard_skipped_count=loop_guard_skipped_count,
                    loop_guard_reason=loop_guard_reason,
                    run_id_guard=run_id,
                )

                node = db(upsert_page_node, graph, project, snapshot)
                nodes_by_key[current_key] = node

                if source_edge and source_edge.get('source_node'):
                    db(create_page_edge, graph, project, source_edge['source_node'], node, source_edge)

                for item in snapshot.get('elements') or []:
                    element_payload = build_page_element_payload_from_snapshot(node, item)
                    if not element_payload:
                        continue
                    graph_element, synced = db(
                        persist_page_element,
                        graph,
                        project,
                        node,
                        element_payload,
                        options.sync_elements,
                    )
                    if graph_element:
                        extracted_elements += 1
                        if synced:
                            synced_elements += 1

                if depth >= options.max_depth:
                    continue

                page_action_count = 0
                for action in discover_graph_actions(snapshot, current_url, base_url, options):
                    db(ensure_graph_active, graph.id, run_id)
                    ensure_graph_not_timed_out(started_at, options)
                    if len(clicked_actions) >= options.max_actions or page_action_count >= options.max_actions_per_page:
                        break
                    action_key = action_fingerprint(current_key, action)
                    if action_key in clicked_actions:
                        continue
                    clicked_actions.add(action_key)
                    page_action_count += 1
                    try:
                        target_snapshot = await crawl4ai_click_action_with_retry(
                            crawler,
                            CrawlerRunConfig,
                            action_entry_url,
                            action_path,
                            action,
                            session_id,
                            options.timeout_ms,
                            options.retry_count,
                        )
                    except Exception as exc:
                        failed_actions += 1
                        logger.warning('Page graph action failed graph=%s url=%s action=%s error=%s', graph.id, current_url, action, exc)
                        pending_keys = queued - visited
                        db(
                            update_graph_progress,
                            graph.id,
                            stage='crawling',
                            current_url=current_url,
                            visited_count=len(visited),
                            queued_count=len(pending_keys),
                            discovered_state_count=len(queued),
                            visited_state_count=len(visited),
                            pending_state_count=len(pending_keys),
                            clicked_count=len(clicked_actions),
                            failed_action_count=failed_actions,
                            loop_guard_skipped_count=loop_guard_skipped_count,
                            loop_guard_reason=loop_guard_reason,
                            last_error=str(exc),
                            run_id_guard=run_id,
                        )
                        continue
                    target_url = normalize_url(target_snapshot.get('url') or '')
                    if not target_url or not same_origin(target_url, base_url):
                        continue
                    next_action_path = action_path + [action]
                    target_snapshot['action_path'] = next_action_path
                    target_key = state_key_for_snapshot(target_snapshot)
                    target_snapshot['state_key'] = target_key
                    target_state_key = route_key_for_url(target_url)
                    reject_reason = loop_guard_reject_reason(
                        target_snapshot,
                        action,
                        options,
                        route_state_counts,
                        route_trigger_counts,
                        same_url_visit_counts,
                    )
                    if reject_reason and target_key not in visited and target_key not in queued:
                        loop_guard_skipped_count += 1
                        loop_guard_reason = reject_reason
                        pending_keys = queued - visited
                        db(
                            update_graph_progress,
                            graph.id,
                            stage='crawling',
                            current_url=current_url,
                            visited_count=len(visited),
                            queued_count=len(pending_keys),
                            discovered_state_count=len(queued),
                            visited_state_count=len(visited),
                            pending_state_count=len(pending_keys),
                            clicked_count=len(clicked_actions),
                            failed_action_count=failed_actions,
                            loop_guard_skipped_count=loop_guard_skipped_count,
                            loop_guard_reason=loop_guard_reason,
                            run_id_guard=run_id,
                        )
                        continue
                    edge_payload = {
                        'source_node': node,
                        'trigger_text': action.get('text') or action.get('name') or '',
                        'locator_strategy': action.get('locator_strategy') or '',
                        'locator_value': action.get('locator_value') or '',
                        'keywords': extract_keywords(action.get('text'), action.get('name'), target_state_key),
                        'metadata': {
                            'crawl4ai_action': action,
                            'target_state_key': target_key,
                            'action_category': action.get('category') or 'unknown',
                        },
                    }
                    popup_entries = extract_opened_url_entries(target_snapshot, target_url, base_url)
                    if target_key == current_key:
                        queued_popup_count, skipped_popup_count = await enqueue_opened_url_snapshots(
                            crawler,
                            CrawlerRunConfig,
                            session_id,
                            options,
                            base_url,
                            queue,
                            queued,
                            visited,
                            node,
                            action,
                            action_path,
                            action_entry_url,
                            depth,
                            popup_entries,
                            route_state_counts,
                            route_trigger_counts,
                            same_url_visit_counts,
                        )
                        if skipped_popup_count:
                            loop_guard_skipped_count += skipped_popup_count
                            loop_guard_reason = loop_guard_reason or 'opened_page_loop_guard'
                        if queued_popup_count:
                            pending_keys = queued - visited
                            running_coverage = build_coverage_snapshot(
                                queued,
                                visited,
                                pending_keys,
                                len(clicked_actions),
                                failed_actions,
                                options,
                                status='running',
                                loop_guard_skipped_count=loop_guard_skipped_count,
                                loop_guard_reason=loop_guard_reason,
                            )
                            db(
                                update_graph_progress,
                                graph.id,
                                stage='crawling',
                                current_url=current_url,
                                visited_count=len(visited),
                                queued_count=len(pending_keys),
                                discovered_state_count=len(queued),
                                visited_state_count=len(visited),
                                pending_state_count=len(pending_keys),
                                clicked_count=len(clicked_actions),
                                failed_action_count=failed_actions,
                                loop_guard_skipped_count=loop_guard_skipped_count,
                                loop_guard_reason=loop_guard_reason,
                                run_id_guard=run_id,
                            )
                            db(
                                persist_graph_queue_state,
                                graph.id,
                                queued,
                                visited,
                                queue,
                                clicked_actions,
                                depth,
                                running_coverage,
                                loop_guard_skipped_count,
                                loop_guard_reason,
                                run_id,
                            )
                        continue
                    if target_key in visited:
                        target_node = nodes_by_key.get(target_key)
                        if target_node:
                            db(create_page_edge, graph, project, node, target_node, edge_payload)
                        queued_popup_count, skipped_popup_count = await enqueue_opened_url_snapshots(
                            crawler,
                            CrawlerRunConfig,
                            session_id,
                            options,
                            base_url,
                            queue,
                            queued,
                            visited,
                            node,
                            action,
                            action_path,
                            action_entry_url,
                            depth,
                            popup_entries,
                            route_state_counts,
                            route_trigger_counts,
                            same_url_visit_counts,
                        )
                        if skipped_popup_count:
                            loop_guard_skipped_count += skipped_popup_count
                            loop_guard_reason = loop_guard_reason or 'opened_page_loop_guard'
                        if queued_popup_count:
                            pending_keys = queued - visited
                            running_coverage = build_coverage_snapshot(
                                queued,
                                visited,
                                pending_keys,
                                len(clicked_actions),
                                failed_actions,
                                options,
                                status='running',
                                loop_guard_skipped_count=loop_guard_skipped_count,
                                loop_guard_reason=loop_guard_reason,
                            )
                            db(
                                persist_graph_queue_state,
                                graph.id,
                                queued,
                                visited,
                                queue,
                                clicked_actions,
                                depth,
                                running_coverage,
                                loop_guard_skipped_count,
                                loop_guard_reason,
                                run_id,
                            )
                        continue
                    if target_key in queued:
                        queued_popup_count, skipped_popup_count = await enqueue_opened_url_snapshots(
                            crawler,
                            CrawlerRunConfig,
                            session_id,
                            options,
                            base_url,
                            queue,
                            queued,
                            visited,
                            node,
                            action,
                            action_path,
                            action_entry_url,
                            depth,
                            popup_entries,
                            route_state_counts,
                            route_trigger_counts,
                            same_url_visit_counts,
                        )
                        if skipped_popup_count:
                            loop_guard_skipped_count += skipped_popup_count
                            loop_guard_reason = loop_guard_reason or 'opened_page_loop_guard'
                        if queued_popup_count:
                            pending_keys = queued - visited
                            running_coverage = build_coverage_snapshot(
                                queued,
                                visited,
                                pending_keys,
                                len(clicked_actions),
                                failed_actions,
                                options,
                                status='running',
                                loop_guard_skipped_count=loop_guard_skipped_count,
                                loop_guard_reason=loop_guard_reason,
                            )
                            db(
                                persist_graph_queue_state,
                                graph.id,
                                queued,
                                visited,
                                queue,
                                clicked_actions,
                                depth,
                                running_coverage,
                                loop_guard_skipped_count,
                                loop_guard_reason,
                                run_id,
                            )
                        continue
                    queued.add(target_key)
                    route_trigger_counts[target_state_key][trigger_key_for_action(action)] += 1
                    pending_keys = queued - visited
                    queue.append((
                        target_snapshot,
                        depth + 1,
                        edge_payload,
                        next_action_path,
                        action_entry_url,
                    ))
                    running_coverage = build_coverage_snapshot(
                        queued,
                        visited,
                        pending_keys,
                        len(clicked_actions),
                        failed_actions,
                        options,
                    status='running',
                    loop_guard_skipped_count=loop_guard_skipped_count,
                    loop_guard_reason=loop_guard_reason,
                )
                    db(
                        update_graph_progress,
                        graph.id,
                        stage='crawling',
                        current_url=current_url,
                        visited_count=len(visited),
                        queued_count=len(pending_keys),
                        discovered_state_count=len(queued),
                        visited_state_count=len(visited),
                        pending_state_count=len(pending_keys),
                        clicked_count=len(clicked_actions),
                        failed_action_count=failed_actions,
                        loop_guard_skipped_count=loop_guard_skipped_count,
                        loop_guard_reason=loop_guard_reason,
                        run_id_guard=run_id,
                    )
                    db(
                        persist_graph_queue_state,
                        graph.id,
                        queued,
                        visited,
                        queue,
                        clicked_actions,
                        depth,
                        running_coverage,
                        loop_guard_skipped_count,
                        loop_guard_reason,
                        run_id,
                    )
                    queued_popup_count, skipped_popup_count = await enqueue_opened_url_snapshots(
                        crawler,
                        CrawlerRunConfig,
                        session_id,
                        options,
                        base_url,
                        queue,
                        queued,
                        visited,
                        node,
                        action,
                        action_path,
                        action_entry_url,
                        depth,
                        popup_entries,
                        route_state_counts,
                        route_trigger_counts,
                        same_url_visit_counts,
                    )
                    if skipped_popup_count:
                        loop_guard_skipped_count += skipped_popup_count
                        loop_guard_reason = loop_guard_reason or 'opened_page_loop_guard'
                    if queued_popup_count:
                        pending_keys = queued - visited
                        running_coverage = build_coverage_snapshot(
                            queued,
                            visited,
                            pending_keys,
                            len(clicked_actions),
                            failed_actions,
                            options,
                            status='running',
                            loop_guard_skipped_count=loop_guard_skipped_count,
                            loop_guard_reason=loop_guard_reason,
                        )
                        db(
                            persist_graph_queue_state,
                            graph.id,
                            queued,
                            visited,
                            queue,
                            clicked_actions,
                            depth,
                            running_coverage,
                            loop_guard_skipped_count,
                            loop_guard_reason,
                            run_id,
                        )
                pending_keys = queued - visited
                running_coverage = build_coverage_snapshot(
                    queued,
                    visited,
                    pending_keys,
                    len(clicked_actions),
                    failed_actions,
                    options,
                    status='running',
                    loop_guard_skipped_count=loop_guard_skipped_count,
                    loop_guard_reason=loop_guard_reason,
                )
                db(
                    persist_graph_queue_state,
                    graph.id,
                    queued,
                    visited,
                    queue,
                    clicked_actions,
                    depth,
                    running_coverage,
                    loop_guard_skipped_count,
                    loop_guard_reason,
                    run_id,
                )

        db(ensure_graph_active, graph.id, run_id)
        pending_keys = queued - visited
        final_coverage = build_coverage_snapshot(
            queued,
            visited,
            pending_keys,
            len(clicked_actions),
            failed_actions,
            options,
            status='completed',
            loop_guard_skipped_count=loop_guard_skipped_count,
            loop_guard_reason=loop_guard_reason,
        )
        final_coverage = merge_menu_coverage_into_coverage(final_coverage, menu_coverage)
        db(
            persist_graph_queue_state,
            graph.id,
            queued,
            visited,
            queue,
            clicked_actions,
            current_depth,
            final_coverage,
            loop_guard_skipped_count,
            loop_guard_reason,
            run_id,
        )
        db(
            update_graph_progress,
            graph.id,
            stage='completed',
            status='completed',
            visited_count=len(visited),
            queued_count=len(pending_keys),
            discovered_state_count=len(queued),
            visited_state_count=len(visited),
            pending_state_count=len(pending_keys),
            clicked_count=len(clicked_actions),
            failed_action_count=failed_actions,
            coverage_status=final_coverage['coverage_status'],
            coverage_message=final_coverage['coverage_message'],
            termination_reason=final_coverage['termination_reason'],
            max_pages_reached=final_coverage['max_pages_reached'],
            max_actions_reached=final_coverage['max_actions_reached'],
            loop_guard_skipped_count=loop_guard_skipped_count,
            loop_guard_reason=loop_guard_reason,
            run_id_guard=run_id,
        )
        return db(build_crawl_summary, graph, extracted_elements, synced_elements, options, final_coverage, menu_coverage)


def build_crawl_summary(graph, extracted_elements, synced_elements, options, coverage=None, menu_coverage=None):
    return {
        'pages': UIPageNode.objects.filter(graph=graph).count(),
        'elements': extracted_elements,
        'synced_elements': synced_elements,
        'edges': UIPageEdge.objects.filter(graph=graph).count(),
        'max_pages': options.max_pages,
        'max_depth': options.max_depth,
        'coverage': coverage or {},
        'menu_coverage': menu_coverage or {},
    }


def build_existing_crawl_summary(graph, options, coverage=None):
    return {
        'pages': UIPageNode.objects.filter(graph=graph).count(),
        'elements': UIPageElement.objects.filter(graph=graph).count(),
        'synced_elements': UIPageElement.objects.filter(graph=graph, element_id__isnull=False).count(),
        'edges': UIPageEdge.objects.filter(graph=graph).count(),
        'max_pages': options.max_pages,
        'max_depth': options.max_depth,
        'coverage': coverage or {},
    }


async def crawl4ai_login_and_snapshot(crawler, CrawlerRunConfig, options, session_id, base_url):
    login_js = build_login_js(options)
    config = CrawlerRunConfig(
        session_id=session_id,
        js_code=login_js,
        wait_for='css:body',
        page_timeout=options.timeout_ms,
        delay_before_return_html=1.5,
        scan_full_page=True,
    )
    result = await crawler.arun(url=options.login_url or options.start_url, config=config)
    snapshot = crawl4ai_result_to_snapshot(result)
    current_url = normalize_url(snapshot.get('url') or '')
    if is_login_url(current_url) or snapshot_looks_like_login(snapshot):
        raise ValueError('自动登录失败：提交后仍停留在登录页，请检查账号密码或填写登录按钮 CSS 选择器')
    if not same_origin(current_url, base_url):
        raise ValueError(f'自动登录失败：登录后跳转到非同源地址 {current_url}')
    return snapshot


def snapshot_looks_like_login(snapshot):
    elements = snapshot.get('elements') or []
    body_text = normalize_keyword_text(snapshot.get('body_text') or '')
    has_password = any((item.get('attributes') or {}).get('type') == 'password' for item in elements)
    has_login_text = any(keyword in body_text for keyword in ('登录', '登陆', '忘记密码', 'login', 'signin'))
    return has_password or has_login_text


async def crawl4ai_snapshot_url(crawler, CrawlerRunConfig, url, session_id, timeout_ms):
    config = CrawlerRunConfig(
        session_id=session_id,
        wait_for='css:body',
        page_timeout=timeout_ms,
        delay_before_return_html=0.8,
        scan_full_page=True,
    )
    result = await crawler.arun(url=url, config=config)
    return crawl4ai_result_to_snapshot(result)


async def crawl4ai_click_action(crawler, CrawlerRunConfig, source_url, action, session_id, timeout_ms):
    script = build_click_action_js(action)
    config = CrawlerRunConfig(
        session_id=session_id,
        js_code=script,
        js_only=True,
        wait_for='css:body',
        page_timeout=timeout_ms,
        delay_before_return_html=1.5,
        scan_full_page=True,
    )
    result = await crawler.arun(url=source_url, config=config)
    return crawl4ai_result_to_snapshot(result)


def crawl4ai_result_to_snapshot(result):
    url = normalize_url(getattr(result, 'url', '') or '')
    html = getattr(result, 'html', '') or getattr(result, 'cleaned_html', '') or ''
    if not html and hasattr(result, 'fit_markdown'):
        html = str(getattr(result, 'fit_markdown') or '')
    return html_to_snapshot(html, url)


def html_to_snapshot(html, url):
    soup = BeautifulSoup(html or '', 'html.parser')
    context = html_snapshot_context(soup, url)
    title = context['document_title']
    body = soup.body or soup
    elements = []
    for tag in body.select('a[href], button, input, textarea, select, [role="button"], [role="link"], [role="menuitem"], [role="tab"], [onclick], [data-testid], [data-test]')[:350]:
        text = compact_text(tag.get_text(' ', strip=True) or tag.get('value') or tag.get('aria-label') or tag.get('placeholder') or tag.get('title'), 200)
        attrs = {
            key: tag.get(key)
            for key in ['id', 'class', 'name', 'type', 'placeholder', 'aria-label', 'title', 'role', 'href', 'data-testid', 'data-test', 'data-cy', 'data-qa']
            if tag.get(key)
        }
        if isinstance(attrs.get('class'), list):
            attrs['class'] = ' '.join(attrs['class'])
        elements.append({
            'tag': tag.name,
            'role': tag.get('role') or '',
            'text': text,
            'attributes': attrs,
            'css_path': stable_soup_css_selector(tag),
            'xpath': stable_soup_xpath(tag),
            'bounds': {},
        })
    links = [
        {'href': urljoin(url, tag.get('href') or ''), 'text': compact_text(tag.get_text(' ', strip=True), 200)}
        for tag in body.select('a[href]')[:250]
    ]
    snapshot = {
        'title': title,
        **context,
        'url': url,
        'body_text': compact_text(body.get_text(' ', strip=True), 5000),
        'elements': elements,
        'links': links,
    }
    snapshot['semantic_title'] = select_semantic_page_title(snapshot)
    return snapshot


def stable_soup_css_selector(tag):
    tag_name = tag.name or '*'
    test_id = tag.get('data-testid')
    if is_stable_attribute_value(test_id):
        return f'{tag_name}[data-testid="{css_escape(test_id)}"]'
    name = tag.get('name')
    if is_stable_attribute_value(name):
        return f'{tag_name}[name="{css_escape(name)}"]'
    element_id = tag.get('id')
    if is_stable_attribute_value(element_id):
        return f'#{css_escape(element_id)}'
    placeholder = tag.get('placeholder')
    if is_stable_attribute_value(placeholder):
        return f'{tag_name}[placeholder="{css_escape(placeholder)}"]'
    class_value = tag.get('class') or []
    if isinstance(class_value, str):
        class_value = re.split(r'\s+', class_value)
    stable_classes = [item for item in class_value if item and not VOLATILE_CLASS_RE.search(item) and is_stable_attribute_value(item)][:2]
    if stable_classes:
        return f'{tag_name}.' + '.'.join(css_escape(item) for item in stable_classes)
    return ''


def stable_soup_xpath(tag):
    tag_name = tag.name or '*'
    text = compact_text(tag.get_text(' ', strip=True), 80)
    if text and is_stable_attribute_value(text):
        return f'//{tag_name}[normalize-space(.)={xpath_literal(text)}]'
    for attr in ['aria-label', 'placeholder', 'title', 'name']:
        value = tag.get(attr)
        if is_stable_attribute_value(value):
            return f'//{tag_name}[@{attr}={xpath_literal(value)}]'
    return ''


def build_login_js(options):
    return f"""
(async () => {{
  const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const visible = (el) => {{
    if (!el) return false;
    const style = getComputedStyle(el);
    const rect = el.getBoundingClientRect();
    return style.display !== 'none' && style.visibility !== 'hidden' && rect.width > 0 && rect.height > 0 && !el.disabled;
  }};
  const first = (selectors) => {{
    for (const selector of selectors) {{
      if (!selector) continue;
      try {{
        const items = Array.from(document.querySelectorAll(selector));
        const found = items.find(visible);
        if (found) return found;
      }} catch (e) {{}}
    }}
    return null;
  }};
  const setValue = (el, value) => {{
    const proto = el instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    const setter = Object.getOwnPropertyDescriptor(proto, 'value')?.set;
    if (setter) setter.call(el, value);
    else el.value = value;
    el.dispatchEvent(new InputEvent('input', {{ bubbles: true, inputType: 'insertText', data: value }}));
    el.dispatchEvent(new Event('change', {{ bubbles: true }}));
    el.dispatchEvent(new Event('blur', {{ bubbles: true }}));
  }};
  const username = first({json.dumps(login_username_selectors(options), ensure_ascii=False)});
  const password = first({json.dumps(login_password_selectors(options), ensure_ascii=False)});
  if (!password) throw new Error('未找到密码输入框');
  if ({json.dumps(bool(options.username))} && !username) throw new Error('未找到账号输入框');
  if (username) {{
    username.focus();
    setValue(username, {json.dumps(options.username, ensure_ascii=False)});
  }}
  password.focus();
  setValue(password, {json.dumps(options.password, ensure_ascii=False)});
  await sleep(500);
  const buttons = Array.from(document.querySelectorAll({json.dumps(login_button_selector(options), ensure_ascii=False)})).filter(visible);
  const button = buttons.find((el) => /登录|登陆|立即登录|login|sign\\s*in/i.test(el.innerText || el.value || '')) || buttons[0];
  if (button) {{
    button.focus();
    button.dispatchEvent(new MouseEvent('mousedown', {{ bubbles: true }}));
    button.dispatchEvent(new MouseEvent('mouseup', {{ bubbles: true }}));
    button.click();
  }} else {{
    password.dispatchEvent(new KeyboardEvent('keydown', {{ key: 'Enter', code: 'Enter', bubbles: true }}));
    password.dispatchEvent(new KeyboardEvent('keyup', {{ key: 'Enter', code: 'Enter', bubbles: true }}));
  }}
  await sleep(4000);
}})();
"""


def login_username_selectors(options):
    selectors = [options.username_selector] if options.username_selector else []
    selectors.extend([
        'input[name="username"]', 'input[name="user"]', 'input[name="userName"]', 'input[name="account"]',
        'input[name="loginName"]', 'input[name="phone"]', 'input[name="mobile"]',
        'input[autocomplete="username"]', 'input[placeholder*="账号"]', 'input[placeholder*="用户"]',
        'input[placeholder*="用户名"]', 'input[placeholder*="手机"]', 'input[placeholder*="邮箱"]',
        'input[placeholder*="username" i]', 'input[placeholder*="account" i]', 'input[placeholder*="email" i]',
        'input[type="text"]', 'input:not([type])',
    ])
    return [item for item in selectors if item]


def login_password_selectors(options):
    selectors = [options.password_selector] if options.password_selector else []
    selectors.extend([
        'input[type="password"]', 'input[name="password"]', 'input[autocomplete="current-password"]',
        'input[placeholder*="密码"]', 'input[placeholder*="password" i]',
    ])
    return [item for item in selectors if item]


def login_button_selector(options):
    selectors = [options.submit_selector] if options.submit_selector else []
    selectors.extend([
        'button[type="submit"]', 'input[type="submit"]', 'button', '[role="button"]',
        '.login button', '.login-form button', 'form button',
    ])
    return ','.join(item for item in selectors if item)


def discover_graph_actions(snapshot, current_url, base_url):
    actions = []
    for link in discover_navigation_links(snapshot, current_url, base_url):
        actions.append({
            'text': link.get('text') or '',
            'name': link.get('text') or '',
            'locator_strategy': 'text' if link.get('text') else '',
            'locator_value': compact_text(link.get('text'), 200) if link.get('text') else '',
            'href': link.get('href') or '',
            'kind': 'link',
        })
    for item in snapshot.get('elements') or []:
        text = compact_text(item.get('text') or (item.get('attributes') or {}).get('aria-label'), 120)
        if not text or DANGEROUS_TEXT_RE.search(text):
            continue
        role = str(item.get('role') or '').lower()
        tag = str(item.get('tag') or '').lower()
        if tag not in {'a', 'button'} and role not in {'button', 'link', 'menuitem', 'tab'}:
            continue
        candidates = build_locator_candidates(item)
        best = sorted(candidates, key=score_locator, reverse=True)[0] if candidates else None
        if not best:
            continue
        actions.append({
            'text': text,
            'name': text,
            'locator_strategy': locator_name_for_strategy(best.get('strategy')),
            'locator_value': best.get('value'),
            'href': (item.get('attributes') or {}).get('href') or '',
            'kind': 'click',
        })
    seen = set()
    unique = []
    for action in actions:
        key = (action.get('text'), action.get('locator_strategy'), action.get('locator_value'), action.get('href'))
        if key not in seen:
            seen.add(key)
            unique.append(action)
    return unique[:80]


def action_fingerprint(source_url, action):
    return '|'.join([
        route_key_for_url(source_url),
        str(action.get('kind') or ''),
        str(action.get('locator_strategy') or ''),
        str(action.get('locator_value') or ''),
        str(action.get('href') or ''),
    ])


def build_click_action_js(action):
    if action.get('href'):
        return f"window.location.href = {json.dumps(action['href'], ensure_ascii=False)};"
    strategy = str(action.get('locator_strategy') or '').lower()
    value = action.get('locator_value') or ''
    text = action.get('text') or action.get('name') or ''
    return f"""
(async () => {{
  const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const visible = (el) => {{
    if (!el) return false;
    const style = getComputedStyle(el);
    const rect = el.getBoundingClientRect();
    return style.display !== 'none' && style.visibility !== 'hidden' && rect.width > 0 && rect.height > 0 && !el.disabled;
  }};
  let elements = [];
  const strategy = {json.dumps(strategy)};
  const value = {json.dumps(value, ensure_ascii=False)};
  const text = {json.dumps(text, ensure_ascii=False)};
  try {{
    if (strategy === 'id') elements = Array.from(document.querySelectorAll('#' + CSS.escape(value)));
    else if (strategy === 'name') elements = Array.from(document.querySelectorAll('[name="' + CSS.escape(value) + '"]'));
    else if (strategy === 'placeholder') elements = Array.from(document.querySelectorAll('[placeholder="' + value.replace(/"/g, '\\\\"') + '"]'));
    else if (strategy === 'test-id') elements = Array.from(document.querySelectorAll('[data-testid="' + CSS.escape(value) + '"]'));
    else if (strategy === 'css') elements = Array.from(document.querySelectorAll(value));
  }} catch (e) {{}}
  if (!elements.length && text) {{
    elements = Array.from(document.querySelectorAll('a,button,[role="button"],[role="link"],[role="menuitem"],[role="tab"]')).filter((el) => (el.innerText || el.value || '').trim() === text);
  }}
  const target = elements.find(visible) || elements[0];
  if (target) target.click();
  await sleep(1800);
}})();
"""


def state_key_for_snapshot(snapshot):
    url = normalize_url(snapshot.get('url') or '')
    route_key = route_key_for_url(url) or '/'
    body_text = normalize_keyword_text(snapshot.get('body_text') or '')
    body_text = re.sub(r'\d{4,}', '', body_text)
    element_bits = []
    for item in (snapshot.get('elements') or [])[:160]:
        attrs = item.get('attributes') or {}
        stable_attrs = []
        for attr in ('data-testid', 'data-test', 'data-cy', 'name', 'aria-label', 'placeholder', 'title', 'href'):
            value = attrs.get(attr)
            if value and is_stable_attribute_value(value):
                stable_attrs.append(f'{attr}={value}')
        element_bits.append('|'.join([
            str(item.get('tag') or ''),
            str(item.get('role') or ''),
            compact_text(item.get('text'), 80),
            ';'.join(stable_attrs),
        ]))
    digest_source = '\n'.join([
        route_key,
        compact_text(snapshot.get('title'), 200),
        compact_text(snapshot.get('semantic_title'), 200),
        compact_text(snapshot.get('modal_title'), 200),
        compact_text(snapshot.get('heading_text'), 200),
        compact_text(snapshot.get('breadcrumb_text'), 240),
        compact_text(snapshot.get('active_navigation_text'), 200),
        compact_text(body_text, 1800),
        '\n'.join(element_bits),
    ])
    digest = hashlib.sha1(digest_source.encode('utf-8', errors='ignore')).hexdigest()[:12]
    return f'{route_key}::state:{digest}'[:500]


def build_snapshot_js():
    return f"""
const __pageGraphSleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
await __pageGraphSleep(1000);
return {{ snapshot: await ({page_extract_script()})() }};
"""


def build_force_navigation_snapshot_js(url):
    return f"""
const __pageGraphSleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const __targetUrl = {json.dumps(url, ensure_ascii=False)};
if (location.href !== __targetUrl) {{
  location.href = __targetUrl;
  await __pageGraphSleep(2500);
}}
await __pageGraphSleep(1200);
return {{ snapshot: await ({page_extract_script()})() }};
"""


def build_menu_discovery_js(options, target_url=''):
    explicit_selector = options.menu_container_selector or ''
    return f"""
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const explicitSelector = {json.dumps(explicit_selector, ensure_ascii=True)};
const targetUrl = {json.dumps(target_url or '', ensure_ascii=True)};
const maxItems = {int(options.menu_max_items)};
const visible = (el) => {{
  if (!el) return false;
  const style = getComputedStyle(el);
  const rect = el.getBoundingClientRect();
  return style.display !== 'none' && style.visibility !== 'hidden' && rect.width > 0 && rect.height > 0;
}};
const textOf = (el) => (el?.innerText || el?.textContent || el?.getAttribute?.('aria-label') || el?.getAttribute?.('title') || '').trim().replace(/\\s+/g, ' ');
const menuTextOf = (el) => (
  el?.querySelector?.('.menu-text')?.innerText
  || el?.querySelector?.('.menu-text')?.textContent
  || el?.getAttribute?.('full-path')
  || textOf(el)
).trim().replace(/\\s+/g, ' ');
const cssEscape = (value) => window.CSS && CSS.escape ? CSS.escape(value) : String(value).replace(/["\\\\]/g, '\\\\$&');
const cssPath = (el) => {{
  if (!el || !el.tagName) return '';
  const fullPath = el.getAttribute('full-path');
  if (fullPath) return `${{el.tagName.toLowerCase()}}[full-path="${{String(fullPath).replace(/["\\\\]/g, '\\\\$&')}}"]`;
  const dataId = el.getAttribute('data-id');
  if (dataId && /^\\d+$/.test(dataId)) return `${{el.tagName.toLowerCase()}}[data-id="${{cssEscape(dataId)}}"]`;
  const testId = el.getAttribute('data-testid') || el.getAttribute('data-test') || el.getAttribute('data-cy');
  if (testId) return `${{el.tagName.toLowerCase()}}[data-testid="${{cssEscape(testId)}}"]`;
  const id = el.getAttribute('id');
  if (id && !/^\\d/.test(id) && id.length < 80) return `#${{cssEscape(id)}}`;
  const index = Array.from(el.parentElement?.children || []).filter((item) => item.tagName === el.tagName).indexOf(el) + 1;
  const parent = el.parentElement && el.parentElement !== document.body ? cssPath(el.parentElement) : el.tagName.toLowerCase();
  return `${{parent}} > ${{el.tagName.toLowerCase()}}:nth-of-type(${{Math.max(1, index)}})`;
}};
const xpathLiteral = (value) => {{
  const text = String(value || '');
  if (!text.includes("'")) return `'${{text}}'`;
  if (!text.includes('"')) return `"${{text}}"`;
  return '';
}};
const xpathFor = (el) => {{
  const text = textOf(el);
  const literal = xpathLiteral(text);
  if (text && text.length <= 80 && literal) return `//*[normalize-space(.)=${{literal}}]`;
  return '';
}};
const absoluteUrl = (url) => {{
  if (!url) return '';
  try {{
    const next = new URL(String(url), location.href);
    if (['javascript:', 'mailto:', 'tel:'].includes(next.protocol)) return '';
    return next.href;
  }} catch (e) {{
    return '';
  }}
}};
const selectorList = [
  explicitSelector,
  '.plt-menu',
  '.virtually-list__client',
  '.virtually-menu-container',
  'aside.nav',
  '.el-menu',
  '.el-scrollbar .el-menu',
  '[role="menu"]',
  'aside',
  '[class*="sidebar" i]',
  '[class*="sider" i]',
  '[class*="side-bar" i]',
  '[class*="nav" i]',
  '[class*="menu" i]'
].filter(Boolean);
const routePart = (url) => {{
  try {{
    const parsed = new URL(url, location.href);
    return `${{parsed.pathname}}${{parsed.search}}${{parsed.hash}}`;
  }} catch (e) {{
    return String(url || '');
  }}
}};
if (targetUrl && routePart(location.href) !== routePart(targetUrl)) {{
  location.href = targetUrl;
  for (let i = 0; i < 50; i += 1) {{
    await sleep(200);
    if (routePart(location.href) === routePart(targetUrl)) break;
  }}
  await sleep(1800);
}}
for (let i = 0; i < 75; i += 1) {{
  const found = selectorList.some((selector) => {{
    try {{
      return Array.from(document.querySelectorAll(selector)).some(visible);
    }} catch (e) {{
      return false;
    }}
  }});
  if (found) break;
  await sleep(200);
}}
const candidateContainers = () => {{
  const containers = [];
  for (const selector of selectorList) {{
    try {{
      for (const el of Array.from(document.querySelectorAll(selector))) {{
        if (visible(el) && !containers.includes(el)) containers.push(el);
      }}
    }} catch (e) {{}}
  }}
  return containers;
}};
const selectorCounts = {{}};
for (const selector of selectorList) {{
  try {{
    selectorCounts[selector] = Array.from(document.querySelectorAll(selector)).filter(visible).length;
  }} catch (e) {{
    selectorCounts[selector] = -1;
  }}
}}
const menuItemSelector = [
  '[full-path]',
  '.virtually-menu-item',
  '.virtually-tree-item-container',
  '.el-menu-item',
  '.el-sub-menu__title',
  '[role="menuitem"]',
  '[role="treeitem"]',
  'li[class*="menu" i]',
  'a[href]',
  'button'
].join(',');
const containers = candidateContainers();
for (let round = 0; round < 3; round += 1) {{
  for (const container of containers) {{
    const expandableItems = Array.from(container.querySelectorAll('.el-sub-menu__title,[aria-expanded="false"],[full-path] .virtually-tree-icon,.virtually-menu-item'))
      .filter((item) => {{
        if (item.matches('.el-menu-item')) return false;
        const href = item.getAttribute('href') || item.querySelector?.('a[href]')?.getAttribute('href') || '';
        if (href) return false;
        if (item.matches('[aria-expanded="false"]')) return true;
        if (item.matches('[full-path] .virtually-tree-icon')) return true;
        if (item.matches('.virtually-menu-item') && item.querySelector?.('.virtually-tree-icon')) return true;
        const parent = item.closest('.el-sub-menu,[role="treeitem"],li');
        return Boolean(parent?.querySelector?.('.el-menu,.el-sub-menu,[role="menu"]'));
      }});
    for (const item of expandableItems) {{
      if (!visible(item)) continue;
      const before = textOf(item);
      if (!before) continue;
      try {{
        item.scrollIntoView({{ block: 'center', inline: 'nearest' }});
        item.dispatchEvent(new MouseEvent('mousedown', {{ bubbles: true, cancelable: true, view: window }}));
        item.dispatchEvent(new MouseEvent('mouseup', {{ bubbles: true, cancelable: true, view: window }}));
        item.click();
        await sleep(120);
      }} catch (e) {{}}
    }}
    try {{
      const previous = container.scrollTop;
      container.scrollTop = 0;
      await sleep(80);
      container.scrollTop = container.scrollHeight;
      await sleep(120);
      container.scrollTop = previous;
    }} catch (e) {{}}
  }}
}}
const menuItems = [];
const seen = new Set();
const collectMenuItems = (container) => {{
  const candidates = Array.from(container.querySelectorAll(menuItemSelector)).filter(visible);
  for (const el of candidates) {{
    const fullPath = String(el.getAttribute?.('full-path') || el.closest?.('[full-path]')?.getAttribute?.('full-path') || '').trim();
    const text = menuTextOf(el);
    const link = el.matches('a[href]') ? el : el.querySelector('a[href]');
    const href = absoluteUrl(link?.getAttribute('href') || el.getAttribute('href') || '');
    if (!text && !href && !fullPath) continue;
    const pathParts = fullPath
      ? fullPath.replace(/>/g, '/').split(/[\\\\/]+/).map((part) => part.trim()).filter(Boolean)
      : [];
    let cursor = el;
    while (!pathParts.length && cursor && cursor !== container && pathParts.length < 6) {{
      if (cursor.matches?.('.el-sub-menu,.el-menu-item,[role="menuitem"],[role="treeitem"],li,[full-path],.virtually-menu-item')) {{
        const title = cursor.querySelector?.(':scope > .el-sub-menu__title') || cursor.querySelector?.('.menu-text') || cursor;
        const part = menuTextOf(title);
        if (part && !pathParts.includes(part)) pathParts.unshift(part);
      }}
      cursor = cursor.parentElement;
    }}
    if (text && !pathParts.includes(text)) pathParts.push(text);
    const level = Math.max(0, pathParts.length - 1);
    const key = `${{text}}|${{href}}|${{pathParts.join('/')}}`;
    if (seen.has(key)) continue;
    seen.add(key);
    const clickable = el.closest?.('[full-path]') || el.closest?.('.virtually-menu-item') || el;
    const stableCss = cssPath(clickable);
    menuItems.push({{
      text: text || pathParts[pathParts.length - 1] || '',
      path: pathParts.join(' / '),
      path_parts: pathParts,
      level,
      href,
      locator_strategy: stableCss ? 'css' : 'text',
      locator_value: stableCss || text,
      css_path: stableCss,
      xpath: xpathFor(clickable)
    }});
    if (menuItems.length >= maxItems) break;
  }}
}};
for (const container of containers) {{
  const scrollTargets = [container, ...Array.from(container.querySelectorAll('.virtually-list__client,.virtually-menu-container,[data-id="client"]'))]
    .filter((item, index, list) => item && list.indexOf(item) === index);
  for (const scrollTarget of scrollTargets) {{
    collectMenuItems(container);
    const maxScroll = Math.max(0, scrollTarget.scrollHeight - scrollTarget.clientHeight);
    if (maxScroll > 0) {{
      const step = Math.max(120, Math.floor(scrollTarget.clientHeight * 0.8) || 240);
      const previous = scrollTarget.scrollTop;
      for (let top = 0; top <= maxScroll && menuItems.length < maxItems; top += step) {{
        try {{
          scrollTarget.scrollTop = top;
          await sleep(80);
        }} catch (e) {{}}
        collectMenuItems(container);
      }}
      try {{
        scrollTarget.scrollTop = maxScroll;
        await sleep(120);
      }} catch (e) {{}}
      collectMenuItems(container);
      try {{
        scrollTarget.scrollTop = previous;
      }} catch (e) {{}}
    }}
    if (menuItems.length >= maxItems) break;
  }}
  if (menuItems.length >= maxItems) break;
}}
return {{
  menu_items: menuItems,
  diagnostics: {{
    requested_url: targetUrl,
    actual_url: location.href,
    route_matched: !targetUrl || routePart(location.href) === routePart(targetUrl),
    explicit_selector: explicitSelector,
    selector_counts: selectorCounts,
    container_count: containers.length,
    body_text: (document.body ? document.body.innerText : '').replace(/\\s+/g, ' ').trim().slice(0, 500)
  }},
  url: location.href
}};
"""


def route_matches_configured_entry(actual_url, configured_url):
    actual_route = route_key_for_url(actual_url)
    configured_route = route_key_for_url(configured_url)
    if not actual_route or not configured_route:
        return False
    if actual_route == configured_route:
        return True
    actual_parsed = urlparse(normalize_url(actual_url))
    configured_parsed = urlparse(normalize_url(configured_url))
    actual_fragment_path = (actual_parsed.fragment or '').split('?', 1)[0].strip('/')
    configured_fragment_path = (configured_parsed.fragment or '').split('?', 1)[0].strip('/')
    if actual_fragment_path and configured_fragment_path and actual_fragment_path == configured_fragment_path:
        actual_query = dict(parse_qsl(actual_parsed.query, keep_blank_values=True))
        configured_query = dict(parse_qsl(configured_parsed.query, keep_blank_values=True))
        if '?' in actual_parsed.fragment:
            actual_query.update(dict(parse_qsl(actual_parsed.fragment.split('?', 1)[1], keep_blank_values=True)))
        if '?' in configured_parsed.fragment:
            configured_query.update(dict(parse_qsl(configured_parsed.fragment.split('?', 1)[1], keep_blank_values=True)))
        configured_path_id = configured_query.get('pathId') or configured_query.get('pathid')
        actual_path_id = actual_query.get('pathId') or actual_query.get('pathid')
        return not configured_path_id or configured_path_id == actual_path_id
    return False


async def crawl4ai_login_and_snapshot(crawler, CrawlerRunConfig, options, session_id, base_url):
    config = CrawlerRunConfig(
        session_id=session_id,
        js_code=build_login_js(options),
        wait_for='css:body',
        page_timeout=options.timeout_ms,
        wait_for_timeout=options.timeout_ms,
        delay_before_return_html=0.2,
        scan_full_page=True,
        simulate_user=True,
    )
    result = await crawler.arun(url=options.login_url or options.start_url, config=config)
    error = extract_js_error(result)
    if error:
        raise ValueError(f'自动登录失败：{error}')
    snapshot = crawl4ai_result_to_snapshot(result)
    current_url = normalize_url(snapshot.get('url') or '')
    logger.info(
        'Page graph crawl4ai login snapshot url=%s title=%s elements=%s text=%s',
        current_url,
        snapshot.get('title'),
        len(snapshot.get('elements') or []),
        compact_text(snapshot.get('body_text'), 200),
    )
    if (options.username or options.password) and (is_login_url(current_url) or snapshot_looks_like_login(snapshot)):
        raise ValueError(
            '提交后仍停留在登录页。请检查账号密码，或填写账号输入框、密码输入框、登录按钮 CSS 选择器。'
        )
    if not same_origin(current_url, base_url):
        raise ValueError(f'登录后跳转到非同源地址 {current_url}')
    return snapshot


def snapshot_looks_like_login(snapshot):
    elements = snapshot.get('elements') or []
    body_text = normalize_keyword_text(snapshot.get('body_text') or '')
    has_password = any((item.get('attributes') or {}).get('type') == 'password' for item in elements)
    has_login_text = any(keyword in body_text for keyword in ('登录', '登陆', '忘记密码', 'login', 'signin'))
    return has_password or has_login_text


async def crawl4ai_snapshot_url(crawler, CrawlerRunConfig, url, session_id, timeout_ms, force_navigation=False):
    config = CrawlerRunConfig(
        session_id=session_id,
        js_code=build_force_navigation_snapshot_js(url) if force_navigation else build_snapshot_js(),
        wait_for='css:body',
        page_timeout=timeout_ms,
        wait_for_timeout=timeout_ms,
        delay_before_return_html=0.2,
        scan_full_page=True,
    )
    result = await crawler.arun(url=url, config=config)
    return crawl4ai_result_to_snapshot(result)


async def crawl4ai_discover_menu(crawler, CrawlerRunConfig, options, session_id, entry_url):
    config = CrawlerRunConfig(
        session_id=session_id,
        js_code=build_menu_discovery_js(options, entry_url),
        wait_for='css:body',
        page_timeout=options.timeout_ms,
        wait_for_timeout=options.timeout_ms,
        delay_before_return_html=0.2,
        scan_full_page=True,
        simulate_user=True,
    )
    result = await crawler.arun(url=entry_url, config=config)
    execution = getattr(result, 'js_execution_result', None) or {}
    result_shapes = []
    for item in execution.get('results') or []:
        candidate = None
        if isinstance(item, dict):
            result_shapes.append({
                'keys': list(item.keys())[:20],
                'result_type': type(item.get('result')).__name__,
            })
        if isinstance(item, dict) and item.get('menu_items') is not None:
            candidate = item
        elif isinstance(item, dict) and isinstance(item.get('result'), dict) and item['result'].get('menu_items') is not None:
            candidate = item.get('result')
        elif isinstance(item, dict) and isinstance(item.get('result'), dict) and isinstance(item['result'].get('snapshot'), dict) and item['result']['snapshot'].get('menu_items') is not None:
            candidate = item['result']['snapshot']
        elif isinstance(item, dict) and isinstance(item.get('snapshot'), dict) and item['snapshot'].get('menu_items') is not None:
            candidate = item.get('snapshot')
        elif isinstance(item, dict) and isinstance(item.get('result'), str):
            try:
                parsed = json.loads(item.get('result') or '{}')
                if isinstance(parsed, dict) and parsed.get('menu_items') is not None:
                    candidate = parsed
            except Exception:
                pass
        if candidate:
            diagnostics = candidate.get('diagnostics') if isinstance(candidate.get('diagnostics'), dict) else {}
            return normalize_menu_items(candidate.get('menu_items') or [], options), diagnostics
    snapshot = crawl4ai_result_to_snapshot(result)
    return normalize_menu_items(snapshot.get('menu_items') or [], options), {
        'requested_url': entry_url,
        'actual_url': normalize_url(snapshot.get('url') or ''),
        'fallback_snapshot': True,
        'js_result_shapes': result_shapes,
    }


def normalize_menu_items(items, options):
    normalized = []
    seen = set()
    for index, raw_item in enumerate(items or []):
        if not isinstance(raw_item, dict):
            continue
        text = compact_text(raw_item.get('text') or raw_item.get('label'), 160)
        href = normalize_url(raw_item.get('href') or raw_item.get('url') or '')
        locator_strategy = compact_text(raw_item.get('locator_strategy'), 40)
        locator_value = compact_text(raw_item.get('locator_value'), 500)
        if not text and not href:
            continue
        if href and route_is_blocked(href, options):
            continue
        if action_text_is_blacklisted(text, options):
            continue
        path_parts = [compact_text(part, 80) for part in (raw_item.get('path_parts') or []) if compact_text(part, 80)]
        if text and (not path_parts or path_parts[-1] != text):
            path_parts.append(text)
        path = compact_text(raw_item.get('path') or ' / '.join(path_parts), 240)
        key = '|'.join([
            text.lower(),
            href,
            locator_strategy.lower(),
            locator_value.lower(),
            path.lower(),
        ])
        if key in seen:
            continue
        seen.add(key)
        item_id = hashlib.sha1(key.encode('utf-8', errors='ignore')).hexdigest()[:16]
        normalized.append({
            'id': item_id,
            'text': text,
            'path': path,
            'path_parts': path_parts,
            'level': int(raw_item.get('level') or max(0, len(path_parts) - 1)),
            'href': href,
            'locator_strategy': locator_strategy,
            'locator_value': locator_value,
            'css_path': compact_text(raw_item.get('css_path'), 500),
            'xpath': compact_text(raw_item.get('xpath'), 500),
            'index': index,
        })
        if len(normalized) >= options.menu_max_items:
            break
    return normalized


async def build_menu_seed_queue(crawler, CrawlerRunConfig, options, session_id, base_url, entry_snapshot, graph_id=None, db=None, run_id=None):
    entry_url = normalize_url(entry_snapshot.get('url') or options.start_url)
    menu_items, menu_diagnostics = await crawl4ai_discover_menu(crawler, CrawlerRunConfig, options, session_id, entry_url)
    statuses = {}
    seeds = []
    seen = set()
    if db and graph_id:
        db(update_graph_menu_coverage, graph_id, menu_items, statuses, run_id, menu_diagnostics)
    for menu_item in menu_items:
        menu_id = menu_item.get('id')
        if menu_item.get('href'):
            snapshot, error = await snapshot_menu_href(crawler, CrawlerRunConfig, menu_item, session_id, options, base_url)
        else:
            snapshot, error = await snapshot_menu_click(crawler, CrawlerRunConfig, entry_url, menu_item, session_id, options, base_url)
        if error:
            statuses[menu_id] = {'status': 'failed', 'error': error}
            if db and graph_id:
                db(update_graph_menu_coverage, graph_id, menu_items, statuses, run_id, menu_diagnostics)
            continue
        target_url = normalize_url(snapshot.get('url') or '')
        if not target_url or not same_origin(target_url, base_url):
            statuses[menu_id] = {'status': 'blocked', 'actual_url': target_url, 'error': '菜单跳转到非同源地址'}
            if db and graph_id:
                db(update_graph_menu_coverage, graph_id, menu_items, statuses, run_id, menu_diagnostics)
            continue
        state_key = state_key_for_snapshot(snapshot)
        if state_key in seen:
            statuses[menu_id] = {'status': 'visited', 'actual_url': target_url, 'state_key': state_key}
            if db and graph_id:
                db(update_graph_menu_coverage, graph_id, menu_items, statuses, run_id, menu_diagnostics)
            continue
        seen.add(state_key)
        snapshot['state_key'] = state_key
        snapshot['seed_url'] = menu_item.get('href') or entry_url
        snapshot['_configured_seed'] = True
        snapshot.setdefault('menu_item', {
            'id': menu_id,
            'text': menu_item.get('text') or '',
            'path': menu_item.get('path') or '',
            'href': menu_item.get('href') or '',
        })
        action = menu_item_to_action(menu_item)
        edge_payload = {
            'source_node': None,
            'action_type': 'menu',
            'trigger_text': menu_item.get('text') or menu_item.get('path') or '',
            'locator_strategy': action.get('locator_strategy') or '',
            'locator_value': action.get('locator_value') or '',
            'keywords': extract_keywords(menu_item.get('text'), menu_item.get('path'), route_key_for_url(target_url)),
            'metadata': {
                'menu_item': menu_item,
                'target_state_key': state_key,
                'action_category': 'menu',
            },
        }
        action_path = [] if menu_item.get('href') else [action]
        action_entry_url = target_url if menu_item.get('href') else entry_url
        seeds.append((snapshot, 0, edge_payload, action_path, action_entry_url))
        statuses[menu_id] = {'status': 'visited', 'actual_url': target_url, 'state_key': state_key}
        if db and graph_id:
            db(update_graph_menu_coverage, graph_id, menu_items, statuses, run_id, menu_diagnostics)
    return seeds, build_menu_coverage_snapshot(menu_items, statuses, menu_diagnostics)


async def snapshot_menu_href(crawler, CrawlerRunConfig, menu_item, session_id, options, base_url):
    href = normalize_url(menu_item.get('href') or '')
    if not href or not same_origin(href, base_url) or route_is_blocked(href, options):
        return None, '菜单 URL 被过滤或不是同源地址'
    try:
        snapshot = await crawl4ai_snapshot_url(crawler, CrawlerRunConfig, href, session_id, options.timeout_ms)
    except Exception as exc:
        return None, str(exc)
    actual_url = normalize_url(snapshot.get('url') or '')
    if actual_url and not route_matches_configured_entry(actual_url, href):
        try:
            snapshot = await crawl4ai_snapshot_url(crawler, CrawlerRunConfig, href, session_id, options.timeout_ms, force_navigation=True)
        except Exception as exc:
            return None, f'强制进入菜单 URL 失败: {exc}'
    return snapshot, ''


async def snapshot_menu_click(crawler, CrawlerRunConfig, entry_url, menu_item, session_id, options, base_url):
    action = menu_item_to_action(menu_item)
    if not action.get('locator_value') and not action.get('text'):
        return None, '菜单项缺少可点击定位'
    try:
        snapshot = await crawl4ai_click_action_with_retry(
            crawler,
            CrawlerRunConfig,
            entry_url,
            [],
            action,
            session_id,
            options.timeout_ms,
            options.retry_count,
        )
    except Exception as exc:
        return None, str(exc)
    actual_url = normalize_url(snapshot.get('url') or '')
    if actual_url and route_is_blocked(actual_url, options):
        return None, '点击后路由被过滤'
    return snapshot, ''


def menu_item_to_action(menu_item):
    strategy = menu_item.get('locator_strategy') or ''
    value = menu_item.get('locator_value') or ''
    if not strategy and menu_item.get('css_path'):
        strategy = 'css'
        value = menu_item.get('css_path')
    if not strategy and menu_item.get('xpath'):
        strategy = 'xpath'
        value = menu_item.get('xpath')
    if not strategy:
        strategy = 'text'
        value = menu_item.get('text') or ''
    return {
        'text': menu_item.get('text') or '',
        'name': menu_item.get('path') or menu_item.get('text') or '',
        'locator_strategy': strategy,
        'locator_value': value,
        'href': menu_item.get('href') or '',
        'kind': 'menu',
        'category': 'menu',
    }


async def build_seed_queue(crawler, CrawlerRunConfig, options, session_id, base_url, entry_snapshot):
    seeds = []
    seen = set()
    failures = []
    entry_url = normalize_url(entry_snapshot.get('url') or options.start_url)
    configured_urls = [
        normalize_url(options.start_url),
        *[normalize_url(item) for item in (options.extra_start_urls or ())],
    ]
    configured_url_set = {url for url in configured_urls if url}
    seed_urls = [url for url in configured_urls if url]
    if entry_url and entry_url not in seed_urls:
        seed_urls.append(entry_url)
    for url in seed_urls:
        normalized = normalize_url(url)
        if not normalized or normalized in seen or not same_origin(normalized, base_url):
            continue
        seen.add(normalized)
        if normalized == entry_url:
            snapshot = dict(entry_snapshot)
        else:
            try:
                snapshot = await crawl4ai_snapshot_url(crawler, CrawlerRunConfig, normalized, session_id, options.timeout_ms)
            except Exception as exc:
                logger.warning('Page graph seed snapshot failed url=%s error=%s', normalized, exc)
                failures.append({'url': normalized, 'error': str(exc)})
                continue
        actual_url = normalize_url(snapshot.get('url') or '')
        if normalized != entry_url and not route_matches_configured_entry(actual_url, normalized):
            try:
                snapshot = await crawl4ai_snapshot_url(
                    crawler,
                    CrawlerRunConfig,
                    normalized,
                    session_id,
                    options.timeout_ms,
                    force_navigation=True,
                )
                actual_url = normalize_url(snapshot.get('url') or '')
            except Exception as exc:
                logger.warning('Page graph forced seed navigation failed url=%s error=%s', normalized, exc)
                failures.append({'url': normalized, 'error': f'强制跳转失败: {exc}'})
                continue
        if normalized != entry_url and not route_matches_configured_entry(actual_url, normalized):
            message = f'入口最终停留在 {actual_url or "空地址"}，未到达配置入口 {normalized}'
            logger.warning('Page graph seed route mismatch %s', message)
            failures.append({'url': normalized, 'actual_url': actual_url, 'error': message})
            continue
        state_key = state_key_for_snapshot(snapshot)
        snapshot['state_key'] = state_key
        snapshot.setdefault('seed_url', normalized)
        snapshot['_configured_seed'] = normalized in configured_url_set
        seeds.append((snapshot, 0, None, [], normalize_url(snapshot.get('url') or normalized)))
    if failures:
        entry_snapshot['_seed_failures'] = failures
    return seeds


async def rebuild_resume_queue(graph, CrawlerRunConfig, crawler, session_id, options, base_url, db):
    existing_clicked = db(load_existing_action_fingerprints, graph.id)
    state_queue, state_clicked = db(load_resume_state_queue, graph.id, options.max_depth)
    if not options.rediscover_clicked_actions_on_resume:
        existing_clicked.update(state_clicked)
    queue = []
    queued_keys = set()
    for item in state_queue:
        snapshot = item[0]
        state_key = snapshot.get('state_key') or state_key_for_snapshot(snapshot)
        if state_key in queued_keys:
            continue
        queued_keys.add(state_key)
        queue.append(item)
    nodes = db(load_resume_seed_nodes, graph.id, options.max_pages)
    for node in nodes:
        url = normalize_url(node.get('url') or '')
        if not url or not same_origin(url, base_url):
            continue
        try:
            snapshot = await crawl4ai_snapshot_url(crawler, CrawlerRunConfig, url, session_id, options.timeout_ms)
        except Exception as exc:
            logger.warning('Page graph resume snapshot failed graph=%s url=%s error=%s', graph.id, url, exc)
            continue
        state_key = state_key_for_snapshot(snapshot)
        if state_key in queued_keys:
            continue
        snapshot['state_key'] = state_key
        metadata = node.get('metadata') or {}
        depth = max(0, min(int(metadata.get('depth') or 0), options.max_depth))
        queue.append((snapshot, depth, None, [], normalize_url(snapshot.get('url') or url)))
        queued_keys.add(state_key)
    return queue, existing_clicked


def load_resume_seed_nodes(graph_id, max_pages):
    return list(
        UIPageNode.objects.filter(graph_id=graph_id)
        .order_by('id')
        .values('url', 'route_key', 'metadata')[:max_pages]
    )


def load_existing_action_fingerprints(graph_id):
    fingerprints = set()
    edges = UIPageEdge.objects.filter(graph_id=graph_id).select_related('source').only(
        'locator_strategy',
        'locator_value',
        'trigger_text',
        'metadata',
        'source__route_key',
        'source__url',
    )
    for edge in edges:
        action = {}
        metadata = edge.metadata or {}
        if isinstance(metadata.get('crawl4ai_action'), dict):
            action.update(metadata.get('crawl4ai_action'))
        action.setdefault('kind', action.get('kind') or 'click')
        action.setdefault('text', edge.trigger_text or action.get('text') or action.get('name') or '')
        action.setdefault('locator_strategy', edge.locator_strategy or action.get('locator_strategy') or '')
        action.setdefault('locator_value', edge.locator_value or action.get('locator_value') or '')
        action.setdefault('href', action.get('href') or '')
        source_keys = {
            edge.source.route_key or route_key_for_url(edge.source.url),
            (edge.source.metadata or {}).get('state_key') or '',
        }
        for source_key in source_keys:
            if source_key:
                fingerprints.add(action_fingerprint(source_key, action))
    return fingerprints


async def crawl4ai_click_action(crawler, CrawlerRunConfig, entry_url, action_path, action, session_id, timeout_ms):
    config = CrawlerRunConfig(
        session_id=session_id,
        js_code=build_replay_and_click_js(action_path, action),
        js_only=False,
        wait_for='css:body',
        page_timeout=timeout_ms,
        wait_for_timeout=timeout_ms,
        delay_before_return_html=0.2,
        scan_full_page=True,
        simulate_user=True,
    )
    result = await crawler.arun(url=entry_url, config=config)
    return crawl4ai_result_to_snapshot(result)


async def crawl4ai_click_action_with_retry(crawler, CrawlerRunConfig, entry_url, action_path, action, session_id, timeout_ms, retry_count):
    last_error = None
    for attempt in range(max(0, retry_count) + 1):
        try:
            return await crawl4ai_click_action(crawler, CrawlerRunConfig, entry_url, action_path, action, session_id, timeout_ms)
        except Exception as exc:
            last_error = exc
            if attempt >= retry_count:
                break
    raise last_error


def extract_opened_url_entries(snapshot, current_url, base_url):
    entries = []
    seen = set()
    for item in snapshot.get('opened_urls') or []:
        if not isinstance(item, dict):
            item = {'url': item, 'source': 'window.open'}
        url = normalize_url(urljoin(current_url, item.get('url') or ''))
        if not url or url in seen or not same_origin(url, base_url):
            continue
        if should_skip_record_href(url, item.get('text') or '', current_url):
            continue
        seen.add(url)
        entries.append({
            'url': url,
            'text': compact_text(item.get('text'), 200),
            'source': compact_text(item.get('source') or 'new_page', 80),
            'target': compact_text(item.get('target'), 80),
        })
    return entries[:20]


async def enqueue_opened_url_snapshots(
    crawler,
    CrawlerRunConfig,
    session_id,
    options,
    base_url,
    queue,
    queued,
    visited,
    source_node,
    action,
    action_path,
    action_entry_url,
    depth,
    opened_entries,
    route_state_counts=None,
    route_trigger_counts=None,
    same_url_visit_counts=None,
):
    queued_count = 0
    skipped_count = 0
    next_action_path = action_path + [action]
    for entry in opened_entries or []:
        if len(queued) >= options.max_pages:
            break
        url = normalize_url(entry.get('url') or '')
        if not url or not same_origin(url, base_url):
            continue
        try:
            snapshot = await crawl4ai_snapshot_url(crawler, CrawlerRunConfig, url, session_id, options.timeout_ms)
        except Exception as exc:
            logger.warning('Page graph opened page snapshot failed url=%s error=%s', url, exc)
            continue
        snapshot['action_path'] = next_action_path
        target_url = normalize_url(snapshot.get('url') or url)
        if not target_url or not same_origin(target_url, base_url):
            continue
        target_key = state_key_for_snapshot(snapshot)
        if target_key in queued or target_key in visited:
            continue
        if route_state_counts is not None and route_trigger_counts is not None and same_url_visit_counts is not None:
            reject_reason = loop_guard_reject_reason(
                snapshot,
                action,
                options,
                route_state_counts,
                route_trigger_counts,
                same_url_visit_counts,
            )
            if reject_reason:
                skipped_count += 1
                continue
        snapshot['state_key'] = target_key
        trigger_text = entry.get('text') or action.get('text') or action.get('name') or ''
        target_route_key = route_key_for_url(target_url)
        edge_payload = {
            'source_node': source_node,
            'action_type': 'new_page',
            'trigger_text': trigger_text,
            'locator_strategy': action.get('locator_strategy') or '',
            'locator_value': action.get('locator_value') or '',
            'keywords': extract_keywords(trigger_text, target_key, entry.get('source')),
            'metadata': {
                'crawl4ai_action': action,
                'target_state_key': target_key,
                'action_category': action.get('category') or 'unknown',
                'opened_url': url,
                'opened_source': entry.get('source') or '',
                'opened_target': entry.get('target') or '',
            },
        }
        queued.add(target_key)
        if route_trigger_counts is not None:
            route_trigger_counts[target_route_key][trigger_key_for_action(action)] += 1
        queue.append((snapshot, depth + 1, edge_payload, next_action_path, action_entry_url))
        queued_count += 1
    return queued_count, skipped_count


def crawl4ai_result_to_snapshot(result):
    url = normalize_url(getattr(result, 'url', '') or '')
    js_snapshot = extract_js_snapshot(result)
    if js_snapshot:
        js_snapshot['url'] = normalize_url(js_snapshot.get('url') or url)
        return js_snapshot
    html = getattr(result, 'html', '') or getattr(result, 'cleaned_html', '') or ''
    if not html and hasattr(result, 'fit_markdown'):
        html = str(getattr(result, 'fit_markdown') or '')
    return html_to_snapshot(html, url)


def extract_js_error(result):
    if getattr(result, 'success', True) is False:
        return getattr(result, 'error_message', '') or 'crawl4ai 执行失败'
    execution = getattr(result, 'js_execution_result', None) or {}
    for item in execution.get('results') or []:
        if isinstance(item, dict) and item.get('success') is False:
            return item.get('error') or '页面脚本执行失败'
    return ''


def extract_js_snapshot(result):
    execution = getattr(result, 'js_execution_result', None) or {}
    for item in execution.get('results') or []:
        candidate = None
        if isinstance(item, dict) and item.get('snapshot'):
            candidate = item.get('snapshot')
        elif isinstance(item, dict) and isinstance(item.get('result'), dict) and item['result'].get('snapshot'):
            candidate = item['result'].get('snapshot')
        elif isinstance(item, dict) and {'url', 'elements'}.issubset(item.keys()):
            candidate = item
        if candidate:
            return normalize_snapshot_payload(candidate)
    return None


def normalize_snapshot_payload(snapshot):
    if not isinstance(snapshot, dict):
        return None
    elements = []
    for item in snapshot.get('elements') or []:
        if not isinstance(item, dict):
            continue
        attrs = item.get('attributes') or {}
        if not isinstance(attrs, dict):
            attrs = {}
        elements.append({
            'tag': str(item.get('tag') or '').lower(),
            'role': item.get('role') or attrs.get('role') or '',
            'text': compact_text(item.get('text'), 200),
            'attributes': attrs,
            'container': item.get('container') if isinstance(item.get('container'), dict) else {},
            'css_path': item.get('css_path') or '',
            'xpath': item.get('xpath') or '',
            'bounds': item.get('bounds') or {},
        })
    links = []
    for link in snapshot.get('links') or []:
        if isinstance(link, dict):
            links.append({
                'href': str(link.get('href') or ''),
                'text': compact_text(link.get('text'), 200),
            })
    opened_urls = []
    for item in snapshot.get('opened_urls') or []:
        if isinstance(item, dict):
            url = normalize_url(item.get('url') or item.get('href') or '')
            if not url:
                continue
            opened_urls.append({
                'url': url,
                'text': compact_text(item.get('text') or item.get('name'), 200),
                'source': compact_text(item.get('source'), 80),
                'target': compact_text(item.get('target'), 80),
            })
        else:
            url = normalize_url(item)
            if url:
                opened_urls.append({'url': url, 'text': '', 'source': 'window.open', 'target': ''})
    normalized = {
        'title': compact_text(snapshot.get('title'), 300),
        'document_title': compact_text(snapshot.get('document_title') or snapshot.get('title'), 300),
        'semantic_title': compact_text(snapshot.get('semantic_title'), 160),
        'heading_text': compact_text(snapshot.get('heading_text'), 160),
        'breadcrumb_text': compact_text(snapshot.get('breadcrumb_text'), 240),
        'active_navigation_text': compact_text(snapshot.get('active_navigation_text'), 160),
        'modal_title': compact_text(snapshot.get('modal_title'), 160),
        'url_hints': [
            compact_text(item, 120)
            for item in (snapshot.get('url_hints') or [])
            if is_useful_page_title(item)
        ][:5],
        'url': normalize_url(snapshot.get('url') or ''),
        'body_text': compact_text(snapshot.get('body_text'), 5000),
        'elements': elements,
        'links': links,
        'opened_urls': opened_urls[:20],
    }
    if not normalized['url_hints']:
        normalized['url_hints'] = url_business_hints(normalized['url'])
    normalized['semantic_title'] = select_semantic_page_title(normalized)
    return normalized


def build_login_js(options):
    if not options.username and not options.password:
        return build_snapshot_js()
    return f"""
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const visible = (el) => {{
  if (!el) return false;
  const style = getComputedStyle(el);
  const rect = el.getBoundingClientRect();
  return style.display !== 'none' && style.visibility !== 'hidden' && rect.width > 0 && rect.height > 0 && !el.disabled;
}};
const first = (selectors) => {{
  for (const selector of selectors) {{
    if (!selector) continue;
    try {{
      const found = Array.from(document.querySelectorAll(selector)).find(visible);
      if (found) return found;
    }} catch (e) {{}}
  }}
  return null;
}};
const waitForFirst = async (selectors, timeoutMs = 25000) => {{
  const deadline = Date.now() + timeoutMs;
  let found = first(selectors);
  while (!found && Date.now() < deadline) {{
    await sleep(200);
    found = first(selectors);
  }}
  return found;
}};
const debugLoginState = () => {{
  const bodyText = (document.body?.innerText || '').replace(/\\s+/g, ' ').trim().slice(0, 300);
  const inputs = Array.from(document.querySelectorAll('input,textarea')).slice(0, 12).map((el) => ({{
    type: el.type || '',
    placeholder: el.getAttribute('placeholder') || '',
    id: el.id || '',
    name: el.getAttribute('name') || '',
    cls: el.className || '',
    visible: visible(el)
  }}));
  return `url=${{location.href}}; text=${{bodyText}}; inputs=${{JSON.stringify(inputs)}}`;
}};
const textOf = (el) => (el?.innerText || el?.value || el?.getAttribute?.('aria-label') || el?.getAttribute?.('title') || '').trim();
const clickElement = async (el) => {{
  if (!el) return false;
  el.scrollIntoView({{ block: 'center', inline: 'center' }});
  el.focus?.();
  if (window.PointerEvent) {{
    el.dispatchEvent(new PointerEvent('pointerdown', {{ bubbles: true, cancelable: true, view: window }}));
    el.dispatchEvent(new PointerEvent('pointerup', {{ bubbles: true, cancelable: true, view: window }}));
  }}
  el.dispatchEvent(new MouseEvent('mousedown', {{ bubbles: true, cancelable: true, view: window }}));
  el.dispatchEvent(new MouseEvent('mouseup', {{ bubbles: true, cancelable: true, view: window }}));
  el.dispatchEvent(new MouseEvent('click', {{ bubbles: true, cancelable: true, view: window }}));
  el.click?.();
  await sleep(300);
  return true;
}};
const setValue = (el, value) => {{
  const proto = el instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
  const setter = Object.getOwnPropertyDescriptor(proto, 'value')?.set;
  if (setter) setter.call(el, value);
  else el.value = value;
  el.dispatchEvent(new InputEvent('input', {{ bubbles: true, inputType: 'insertText', data: value }}));
  el.dispatchEvent(new Event('change', {{ bubbles: true }}));
  el.dispatchEvent(new Event('blur', {{ bubbles: true }}));
}};
const password = await waitForFirst({json.dumps(login_password_selectors(options), ensure_ascii=True)}, 25000);
if (!password) throw new Error('\\u672a\\u627e\\u5230\\u5bc6\\u7801\\u8f93\\u5165\\u6846: ' + debugLoginState());
const visibleInputs = Array.from(document.querySelectorAll('input,textarea'))
  .filter((el) => visible(el) && !['hidden','password','checkbox','radio','submit','button'].includes(String(el.type || '').toLowerCase()));
let username = await waitForFirst({json.dumps(login_username_selectors(options), ensure_ascii=True)}, 3000);
if (!username) {{
  const passwordIndex = visibleInputs.findIndex((el) => {{
    const rect = el.getBoundingClientRect();
    const passRect = password.getBoundingClientRect();
    return rect.top <= passRect.top;
  }});
  username = passwordIndex >= 0 ? visibleInputs[passwordIndex] : visibleInputs[0];
}}
if ({json.dumps(bool(options.username))} && !username) throw new Error('未找到账号输入框');
if (username) {{
  username.focus();
  setValue(username, {json.dumps(options.username, ensure_ascii=True)});
}}
password.focus();
setValue(password, {json.dumps(options.password, ensure_ascii=True)});
await sleep(600);
const explicitButton = first({json.dumps([options.submit_selector] if options.submit_selector else [], ensure_ascii=True)});
const form = password.closest('form') || username?.closest('form');
const formButtons = form ? Array.from(form.querySelectorAll('button,input[type="submit"],[role="button"]')).filter(visible) : [];
const allButtons = Array.from(document.querySelectorAll({json.dumps(login_button_selector(options), ensure_ascii=True)})).filter(visible);
const loginText = /\\u767b\\u5f55|\\u767b\\u9304|login|sign\\s*in/i;
const button = explicitButton
  || formButtons.find((el) => loginText.test(textOf(el)))
  || allButtons.find((el) => loginText.test(textOf(el)))
  || formButtons[0]
  || allButtons[0];
const beforeUrl = location.href;
if (button) {{
  await clickElement(button);
}} else {{
  password.dispatchEvent(new KeyboardEvent('keydown', {{ key: 'Enter', code: 'Enter', bubbles: true }}));
  password.dispatchEvent(new KeyboardEvent('keyup', {{ key: 'Enter', code: 'Enter', bubbles: true }}));
}}
const hasVisiblePassword = () => Array.from(document.querySelectorAll('input[type="password"]')).some(visible);
for (let i = 0; i < 28; i += 1) {{
  await sleep(250);
  if (!hasVisiblePassword()) break;
  if (location.href !== beforeUrl && !hasVisiblePassword()) break;
}}
if (hasVisiblePassword()) {{
  const retryTargets = [
    first(['.loginstart .enter', '.loginstart', '[class*="loginstart"]', '.enter']),
    Array.from(document.querySelectorAll('div,p,span,button,[role="button"]')).find((el) => visible(el) && loginText.test(textOf(el)))
  ].filter(Boolean);
  for (const target of retryTargets) {{
    await clickElement(target);
    for (let i = 0; i < 24; i += 1) {{
      await sleep(250);
      if (!hasVisiblePassword()) break;
    }}
    if (!hasVisiblePassword()) break;
  }}
}}
if (hasVisiblePassword()) {{
  password.dispatchEvent(new KeyboardEvent('keydown', {{ key: 'Enter', code: 'Enter', bubbles: true }}));
  password.dispatchEvent(new KeyboardEvent('keyup', {{ key: 'Enter', code: 'Enter', bubbles: true }}));
  await sleep(2000);
}}
await sleep(1500);
return {{ snapshot: await ({page_extract_script()})() }};
"""


def login_username_selectors(options):
    selectors = [options.username_selector] if options.username_selector else []
    selectors.extend([
        'input[placeholder*="\u8bf7\u8f93\u5165\u8d26\u53f7"]',
        'input[placeholder*="\u8bf7\u8f93\u5165\u7528\u6237"]',
        'input[name="username"]',
        'input[name="user"]',
        'input[name="userName"]',
        'input[name="account"]',
        'input[name="loginName"]',
        'input[autocomplete="username"]',
        'input[placeholder*="账号"]',
        'input[placeholder*="帐号"]',
        'input[placeholder*="用户"]',
        'input[placeholder*="username" i]',
        'input[placeholder*="account" i]',
        'input[type="text"]',
        'input:not([type])',
    ])
    return [item for item in selectors if item]


def login_password_selectors(options):
    selectors = [options.password_selector] if options.password_selector else []
    selectors.extend([
        'input[placeholder*="\u8bf7\u8f93\u5165\u5bc6\u7801"]',
        'input[type="password"]',
        'input[name="password"]',
        'input[autocomplete="current-password"]',
        'input[placeholder*="密码"]',
        'input[placeholder*="password" i]',
    ])
    return [item for item in selectors if item]


def login_button_selector(options):
    selectors = [options.submit_selector] if options.submit_selector else []
    selectors.extend([
        '.loginstart',
        '.loginstart .enter',
        '[class*="loginstart"]',
        'button[type="submit"]',
        'input[type="submit"]',
        'button',
        '[role="button"]',
        '.login button',
        '.login-form button',
        'form button',
    ])
    return ','.join(item for item in selectors if item)


def crawl_option_texts(options, field_name, defaults=()):
    values = list(defaults or ())
    if options is not None:
        values.extend(getattr(options, field_name, ()) or ())
    normalized = []
    seen = set()
    for value in values:
        text = compact_text(value, 200)
        key = text.lower()
        if text and key not in seen:
            seen.add(key)
            normalized.append(text)
    return normalized


def pattern_matches(value, patterns):
    text = str(value or '').lower()
    return any(str(pattern or '').lower() in text for pattern in patterns if str(pattern or '').strip())


def action_text_is_blacklisted(text, options=None):
    normalized_text = normalize_keyword_text(text or '')
    lowered_text = str(text or '').lower()
    for keyword in crawl_option_texts(options, 'action_blacklist_keywords', PAGE_GRAPH_DEFAULT_ACTION_BLACKLIST_KEYWORDS):
        lowered_keyword = str(keyword or '').lower()
        normalized_keyword = normalize_keyword_text(keyword)
        if lowered_keyword and lowered_keyword in lowered_text:
            return True
        if normalized_keyword and normalized_keyword in normalized_text:
            return True
    return False


def route_is_blocked(url, options=None):
    route = route_key_for_url(url)
    blocked_patterns = crawl_option_texts(options, 'blocked_route_patterns', PAGE_GRAPH_DEFAULT_BLOCKED_ROUTE_PATTERNS)
    if pattern_matches(url, blocked_patterns) or pattern_matches(route, blocked_patterns):
        return True
    allowed_patterns = crawl_option_texts(options, 'allowed_route_patterns')
    if allowed_patterns and not (pattern_matches(url, allowed_patterns) or pattern_matches(route, allowed_patterns)):
        return True
    return False


def should_skip_graph_action(text, href='', current_url='', base_url='', options=None):
    if action_text_is_blacklisted(text, options):
        return True
    if href:
        resolved = normalize_url(urljoin(current_url, href))
        if resolved and (not same_origin(resolved, base_url) or route_is_blocked(resolved, options)):
            return True
    return False


def discover_graph_actions(snapshot, current_url, base_url, crawl_options=False):
    options = None if isinstance(crawl_options, bool) else crawl_options
    allow_destructive_actions = crawl_options if isinstance(crawl_options, bool) else bool(getattr(crawl_options, 'allow_destructive_actions', False))
    actions = []
    if route_is_blocked(current_url, options):
        return actions
    for link in discover_navigation_links(snapshot, current_url, base_url):
        text = compact_text(link.get('text'), 120)
        category = classify_graph_action(text, 'link')
        if category == 'destructive' and not allow_destructive_actions:
            continue
        if should_skip_graph_action(text, link.get('href'), current_url, base_url, options):
            continue
        if should_skip_record_href(link.get('href'), text, current_url, options):
            continue
        actions.append({
            'text': text,
            'name': text,
            'locator_strategy': 'text' if text else '',
            'locator_value': text,
            'href': link.get('href') or '',
            'kind': 'link',
            'category': category,
        })
    for item in snapshot.get('elements') or []:
        attrs = item.get('attributes') or {}
        tag = str(item.get('tag') or '').lower()
        text = compact_text(item.get('text') or attrs.get('aria-label') or attrs.get('title') or attrs.get('placeholder'), 120)
        category = classify_graph_action(text, item.get('tag') or item.get('role') or '')
        if category == 'destructive' and not allow_destructive_actions:
            continue
        if not is_clickable_graph_element(item):
            continue
        if should_skip_graph_action(text, attrs.get('href') or '', current_url, base_url, options):
            continue
        if should_skip_record_action(item, text, category, options):
            continue
        candidates = build_locator_candidates(item)
        best = sorted(candidates, key=score_locator, reverse=True)[0] if candidates else None
        if not best:
            continue
        href = attrs.get('href') or ''
        resolved_href = ''
        if href and not str(href).lower().startswith('javascript:'):
            resolved = normalize_url(urljoin(current_url, href))
            if resolved and same_origin(resolved, base_url) and resolved != normalize_url(current_url):
                resolved_href = resolved
        if resolved_href and route_is_blocked(resolved_href, options):
            continue
        if should_skip_record_href(resolved_href or href, text, current_url, options):
            continue
        actions.append({
            'text': text,
            'name': text or attrs.get('name') or attrs.get('aria-label') or attrs.get('title') or tag,
            'locator_strategy': locator_name_for_strategy(best.get('strategy')),
            'locator_value': best.get('value'),
            'href': resolved_href,
            'kind': 'click',
            'category': category,
        })
    seen = set()
    unique = []
    for action in actions:
        key = (action.get('text'), action.get('locator_strategy'), action.get('locator_value'), action.get('href'))
        if key not in seen:
            seen.add(key)
            unique.append(action)
    return unique[:100]


def should_skip_record_action(item, text, category, options=None):
    if action_text_is_blacklisted(text, options):
        return True
    attrs = item.get('attributes') or {}
    container = item.get('container') or {}
    if not isinstance(container, dict):
        container = {}
    normalized = normalize_keyword_text(text or attrs.get('aria-label') or attrs.get('title') or '')
    class_name = str(attrs.get('class') or '')
    container_kind = str(container.get('kind') or '').lower()
    container_class = str(container.get('class_name') or '')
    tag = str(item.get('tag') or '').lower()
    role = str(item.get('role') or attrs.get('role') or '').lower()

    if FUNCTION_ENTRY_TEXT_RE.search(text or ''):
        return False
    if tag in {'a', 'button'} and role in {'menuitem', 'tab', 'treeitem'}:
        return False
    if container_kind in {'navigation', 'toolbar'}:
        return False
    if re.search(r'(menu|nav|sidebar|toolbar|operation|action|btn-group|button-group)', class_name, re.I):
        return False

    is_data_container = container_kind in {'table', 'list'} or re.search(
        r'(table|grid|list|record|row|cell|item-card|data-card|vxe-table|el-table|ant-table)',
        f'{class_name} {container_class}',
        re.I,
    )
    if is_data_container and (category in {'form_action', 'unknown'} or RECORD_ACTION_TEXT_RE.search(text or '')):
        return True
    if RECORD_ACTION_TEXT_RE.search(text or '') and not FUNCTION_ENTRY_TEXT_RE.search(text or ''):
        return True
    if normalized and is_dynamic_token(normalized):
        return True
    return False


def should_skip_record_href(href, text, current_url='', options=None):
    url = normalize_url(urljoin(current_url, href or ''))
    if not url:
        return False
    if route_is_blocked(url, options):
        return True
    if action_text_is_blacklisted(text, options):
        return True
    if FUNCTION_ENTRY_TEXT_RE.search(text or ''):
        return False
    route = route_key_for_url(url)
    if DATA_ROUTE_PARAM_RE.search(route) or DATA_ROUTE_VALUE_RE.search(route):
        return True
    parsed = urlparse(url)
    query_pairs = parse_qsl(parsed.query, keep_blank_values=True)
    fragment_query = parsed.fragment.split('?', 1)[1] if '?' in parsed.fragment else ''
    query_pairs.extend(parse_qsl(fragment_query, keep_blank_values=True))
    volatile_keys = {'id', 'uuid', 'guid', 'recordid', 'record_id', 'businessid', 'business_id', 'processid', 'process_id', 'instanceid', 'instance_id', 'dataid', 'data_id'}
    for key, value in query_pairs:
        normalized_key = normalize_keyword_text(key)
        if normalized_key in volatile_keys or (normalized_key.endswith('id') and is_dynamic_token(value)):
            return True
    return False


def classify_graph_action(text, kind=''):
    normalized = normalize_keyword_text(text or '')
    if text and DANGEROUS_TEXT_RE.search(text):
        return 'destructive'
    if any(keyword in normalized for keyword in ('delete', 'remove', 'logout', 'submit', 'save', 'confirm', 'reset')):
        return 'destructive'
    if any(keyword in normalized for keyword in ('detail', 'edit', 'add', 'new', 'open', 'next', 'view')):
        return 'form_action'
    if NAVIGATION_TEXT_RE.search(text or '') or str(kind).lower() in {'link', 'tab', 'menuitem'}:
        return 'navigation'
    return 'unknown'


def action_fingerprint(source_key, action):
    return '|'.join([
        str(source_key or ''),
        str(action.get('kind') or ''),
        str(action.get('locator_strategy') or ''),
        str(action.get('locator_value') or ''),
        str(action.get('href') or ''),
    ])


def build_replay_and_click_js(action_path, action):
    actions = list(action_path or []) + [action]
    return f"""
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const visible = (el) => {{
  if (!el) return false;
  const style = getComputedStyle(el);
  const rect = el.getBoundingClientRect();
  return style.display !== 'none' && style.visibility !== 'hidden' && rect.width > 0 && rect.height > 0 && !el.disabled;
}};
const cssEscape = (value) => window.CSS && CSS.escape ? CSS.escape(value) : String(value).replace(/["\\\\]/g, '\\\\$&');
const xpathAll = (value) => {{
  const result = [];
  try {{
    const iterator = document.evaluate(value, document, null, XPathResult.ORDERED_NODE_ITERATOR_TYPE, null);
    let node = iterator.iterateNext();
    while (node) {{
      if (node.nodeType === 1) result.push(node);
      node = iterator.iterateNext();
    }}
  }} catch (e) {{}}
  return result;
}};
const textOf = (el) => (el?.innerText || el?.value || el?.getAttribute?.('aria-label') || el?.getAttribute?.('title') || '').trim().replace(/\\s+/g, ' ');
const actionSelector = 'a,button,[role="button"],[role="link"],[role="menuitem"],[role="tab"],[role="treeitem"],[role="option"],[tabindex],div,span,li,section,article';
const queryAction = (action) => {{
  const strategy = String(action.locator_strategy || '').toLowerCase();
  const value = String(action.locator_value || '');
  const text = String(action.text || action.name || '').trim();
  let elements = [];
  try {{
    if (strategy === 'id') elements = Array.from(document.querySelectorAll('#' + cssEscape(value)));
    else if (strategy === 'name') elements = Array.from(document.querySelectorAll('[name="' + cssEscape(value) + '"]'));
    else if (strategy === 'placeholder') elements = Array.from(document.querySelectorAll('input,textarea')).filter((el) => el.getAttribute('placeholder') === value);
    else if (strategy === 'test-id') elements = Array.from(document.querySelectorAll('[data-testid="' + cssEscape(value) + '"]'));
    else if (strategy === 'css') elements = Array.from(document.querySelectorAll(value));
    else if (strategy === 'xpath') elements = xpathAll(value);
    else if (strategy === 'text') elements = Array.from(document.querySelectorAll(actionSelector)).filter((el) => textOf(el) === value);
  }} catch (e) {{}}
  if (!elements.length && text) {{
    elements = Array.from(document.querySelectorAll(actionSelector))
      .filter((el) => {{
        const itemText = textOf(el);
        return itemText === text || itemText.includes(text);
      }});
  }}
  return elements.find(visible) || elements[0] || null;
}};
const waitAfterAction = async (beforeUrl) => {{
  for (let i = 0; i < 40; i += 1) {{
    await sleep(250);
    if (location.href !== beforeUrl) break;
  }}
  await sleep(1500);
}};
const absoluteUrl = (url) => {{
  if (!url) return '';
  try {{
    return new URL(String(url), location.href).href;
  }} catch (e) {{
    return String(url || '');
  }}
}};
const collectLinks = () => new Set(Array.from(document.querySelectorAll('a[href]')).map((el) => absoluteUrl(el.getAttribute('href'))).filter(Boolean));
const openedUrls = [];
const pushOpenedUrl = (url, source, text = '', target = '') => {{
  const normalized = absoluteUrl(url);
  if (!normalized || normalized.startsWith('javascript:') || normalized.startsWith('mailto:') || normalized.startsWith('tel:')) return;
  if (openedUrls.some((item) => item.url === normalized)) return;
  openedUrls.push({{ url: normalized, source, text, target }});
}};
const originalOpen = window.open;
window.open = (url, target, features) => {{
  if (url) {{
    const nextUrl = absoluteUrl(url);
    pushOpenedUrl(nextUrl, 'window.open', '', target || '');
    location.href = nextUrl;
  }}
  return window;
}};
for (const action of {json.dumps(actions, ensure_ascii=True)}) {{
  const beforeUrl = location.href;
  const beforeLinks = collectLinks();
  if (action.href) {{
    pushOpenedUrl(action.href, 'action.href', String(action.text || action.name || ''), '');
    location.href = action.href;
    await waitAfterAction(beforeUrl);
    continue;
  }}
  const target = queryAction(action);
  if (!target) {{
    await sleep(300);
    continue;
  }}
  if (target.tagName && target.tagName.toLowerCase() === 'a' && target.getAttribute('target') === '_blank') {{
    pushOpenedUrl(target.getAttribute('href') || target.href, 'target_blank', textOf(target), target.getAttribute('target') || '');
    target.setAttribute('target', '_self');
  }}
  target.scrollIntoView({{ block: 'center', inline: 'center' }});
  target.dispatchEvent(new MouseEvent('mousedown', {{ bubbles: true, cancelable: true, view: window }}));
  target.dispatchEvent(new MouseEvent('mouseup', {{ bubbles: true, cancelable: true, view: window }}));
  target.click();
  await waitAfterAction(beforeUrl);
  for (const link of collectLinks()) {{
    if (!beforeLinks.has(link)) pushOpenedUrl(link, 'new_link_after_click', String(action.text || action.name || ''), '');
  }}
}}
window.open = originalOpen;
const snapshot = await ({page_extract_script()})();
snapshot.opened_urls = openedUrls;
return {{ snapshot }};
"""


def perform_login_if_needed(page, options):
    if not options.username and not options.password:
        page.goto(options.start_url, wait_until='domcontentloaded', timeout=options.timeout_ms)
        try:
            page.wait_for_load_state('networkidle', timeout=8000)
        except PlaywrightTimeoutError:
            pass
        return page.url

    page.goto(options.login_url or options.start_url, wait_until='domcontentloaded', timeout=options.timeout_ms)
    username_selector = options.username_selector or find_first_existing_selector(
        page,
        [
            'input[name="username"]',
            'input[name="userName"]',
            'input[name="account"]',
            'input[type="text"]',
            'input[placeholder*="账号"]',
            'input[placeholder*="用户"]',
            'input[placeholder*="邮箱"]',
            'input[placeholder*="username" i]',
        ],
    )
    password_selector = options.password_selector or find_first_existing_selector(
        page,
        [
            'input[type="password"]',
            'input[name="password"]',
            'input[placeholder*="密码"]',
            'input[placeholder*="password" i]',
        ],
    )
    if username_selector and options.username:
        page.locator(username_selector).first.fill(options.username)
    if password_selector and options.password:
        page.locator(password_selector).first.fill(options.password)

    submit_selector = options.submit_selector or find_first_existing_selector(
        page,
        [
            'button[type="submit"]',
            'button:has-text("登录")',
            'button:has-text("登 录")',
            'button:has-text("Login")',
            '[role="button"]:has-text("登录")',
        ],
    )
    if submit_selector:
        page.locator(submit_selector).first.click()
    elif password_selector:
        page.locator(password_selector).first.press('Enter')

    try:
        page.wait_for_load_state('networkidle', timeout=8000)
    except PlaywrightTimeoutError:
        pass
    try:
        page.wait_for_timeout(800)
    except Exception:
        pass
    return page.url


def find_first_existing_selector(page, selectors):
    for selector in selectors:
        try:
            if page.locator(selector).count() > 0:
                return selector
        except Exception:
            continue
    return ''


def perform_login_if_needed(page, options):
    if not options.username and not options.password:
        page.goto(options.start_url, wait_until='domcontentloaded', timeout=options.timeout_ms)
        try:
            page.wait_for_load_state('networkidle', timeout=8000)
        except PlaywrightTimeoutError:
            pass
        return page.url

    page.goto(options.login_url or options.start_url, wait_until='domcontentloaded', timeout=options.timeout_ms)
    username_selector = options.username_selector or find_first_existing_selector(
        page,
        [
            'input[name="username"]',
            'input[name="user"]',
            'input[name="userName"]',
            'input[name="account"]',
            'input[name="loginName"]',
            'input[name="phone"]',
            'input[name="mobile"]',
            'input[autocomplete="username"]',
            'input[placeholder*="账号"]',
            'input[placeholder*="用户"]',
            'input[placeholder*="用户名"]',
            'input[placeholder*="手机"]',
            'input[placeholder*="邮箱"]',
            'input[placeholder*="请输入账号"]',
            'input[placeholder*="username" i]',
            'input[placeholder*="account" i]',
            'input[placeholder*="user" i]',
            'input[placeholder*="email" i]',
            'input[type="text"]',
            'input:not([type])',
        ],
    )
    password_selector = options.password_selector or find_first_existing_selector(
        page,
        [
            'input[type="password"]',
            'input[name="password"]',
            'input[autocomplete="current-password"]',
            'input[placeholder*="密码"]',
            'input[placeholder*="请输入密码"]',
            'input[placeholder*="password" i]',
        ],
    )
    if not username_selector:
        username_selector = find_visible_input_near_password(page)
    if not password_selector:
        raise ValueError('自动登录失败：未找到密码输入框，请填写密码输入框 CSS 选择器')
    if options.username and not username_selector:
        raise ValueError('自动登录失败：未找到账号输入框，请填写账号输入框 CSS 选择器')

    logger.info('Page graph login selectors: username=%s password=%s', username_selector, password_selector)
    if username_selector and options.username:
        page.locator(username_selector).first.fill(options.username)
    if password_selector and options.password:
        page.locator(password_selector).first.fill(options.password)

    before_url = normalize_url(page.url)
    clicked = click_login_submit(page, options.submit_selector)
    if not clicked:
        page.locator(password_selector).first.press('Enter')

    wait_for_post_login(page, before_url)
    after_url = normalize_url(page.url)
    logger.info('Page graph login navigation: before=%s after=%s clicked=%s', before_url, after_url, clicked)
    if is_login_url(after_url) or after_url == before_url:
        try:
            if page.locator('input[type="password"]').count() > 0:
                raise ValueError('自动登录失败：提交后仍停留在登录页，请检查账号密码或填写登录按钮 CSS 选择器')
        except ValueError:
            raise
        except Exception:
            pass
    return page.url


def is_login_url(url):
    parsed = urlparse(normalize_url(url))
    value = f'{parsed.path}#{parsed.fragment}'.lower()
    return any(keyword in value for keyword in ('login', 'signin', 'sign-in', 'auth'))


def find_visible_input_near_password(page):
    return find_first_existing_selector(
        page,
        [
            'input:not([type="password"]):not([type="hidden"]):not([disabled])',
            '.login input:not([type="password"]):not([type="hidden"])',
            '.login-form input:not([type="password"]):not([type="hidden"])',
            'form input:not([type="password"]):not([type="hidden"])',
        ],
    )


def click_login_submit(page, explicit_selector=''):
    selectors = [explicit_selector] if explicit_selector else []
    selectors.extend([
        'button[type="submit"]',
        'input[type="submit"]',
        'button:has-text("登录")',
        'button:has-text("登陆")',
        'button:has-text("立即登录")',
        'button:has-text("Sign in")',
        'button:has-text("Sign In")',
        'button:has-text("Login")',
        '[role="button"]:has-text("登录")',
        '[role="button"]:has-text("登陆")',
        '[role="button"]:has-text("Login")',
        '.login button',
        '.login-form button',
        'form button',
        'button',
    ])
    for selector in selectors:
        if not selector:
            continue
        try:
            locator = page.locator(selector)
            count = locator.count()
            for index in range(min(count, 8)):
                item = locator.nth(index)
                if item.is_visible() and item.is_enabled():
                    item.click(timeout=5000)
                    return True
        except Exception:
            continue
    return False


def wait_for_post_login(page, before_url):
    try:
        page.wait_for_url(lambda url: normalize_url(url) != before_url, timeout=10000)
    except Exception:
        pass
    try:
        page.wait_for_load_state('networkidle', timeout=10000)
    except PlaywrightTimeoutError:
        pass
    try:
        page.wait_for_timeout(1200)
    except Exception:
        pass


def upsert_page_node(graph, project, snapshot):
    url = normalize_url(snapshot.get('url') or '')
    route_key = snapshot.get('state_key') or state_key_for_snapshot(snapshot)
    document_title = compact_text(snapshot.get('document_title') or snapshot.get('title'), 300)
    semantic_title = select_semantic_page_title(snapshot)
    function_title = build_function_title(snapshot)
    title = compact_text(function_title or semantic_title or document_title, 300)
    page_text = compact_text(snapshot.get('body_text'), 5000)
    action_path_titles = action_title_parts(snapshot.get('action_path') or [])
    node, _ = UIPageNode.objects.update_or_create(
        graph=graph,
        route_key=route_key,
        defaults={
            'project': project,
            'url': url,
            'path': route_key_for_url(url) or urlparse(url).path or '/',
            'title': title,
            'page_text': page_text,
            'keywords': extract_keywords(
                title,
                function_title,
                ' '.join(action_path_titles),
                snapshot.get('heading_text'),
                snapshot.get('breadcrumb_text'),
                snapshot.get('active_navigation_text'),
                ' '.join(snapshot.get('url_hints') or []),
                page_text,
                route_key,
            ),
            'metadata': {
                'captured_url': snapshot.get('url'),
                'state_key': route_key,
                'depth': snapshot.get('depth', 0),
                'document_title': document_title,
                'semantic_title': title,
                'raw_semantic_title': semantic_title,
                'function_title': function_title,
                'action_path_titles': action_path_titles,
                'modal_title': snapshot.get('modal_title') or '',
                'heading_text': snapshot.get('heading_text') or '',
                'breadcrumb_text': snapshot.get('breadcrumb_text') or '',
                'active_navigation_text': snapshot.get('active_navigation_text') or '',
                'url_hints': snapshot.get('url_hints') or [],
            },
        },
    )
    return node


def build_page_element_payload(node, page, item):
    locators = build_locator_candidates(item)
    best, checked = choose_best_locator(page, locators)
    if not best.get('value'):
        return None

    attrs = item.get('attributes') or {}
    text = compact_text(item.get('text'), 200)
    name = (
        attrs.get('data-page-graph-label')
        or text
        or attrs.get('aria-label')
        or attrs.get('placeholder')
        or attrs.get('title')
        or attrs.get('name')
        or f'{item.get("tag") or "element"}元素'
    )[:240]
    element_type = infer_element_type(item.get('tag'), attrs.get('type'), item.get('role'), text)
    signature = dom_signature(item)
    action_keywords = extract_keywords(name, text, node.title, node.path)
    backup = [
        {'strategy': candidate.get('strategy'), 'value': candidate.get('value'), 'match_count': candidate.get('match_count')}
        for candidate in checked
        if candidate.get('value') != best.get('value')
    ][:5]

    return {
        'name': name,
        'role': item.get('role') or '',
        'element_type': element_type,
        'text': text,
        'locator_strategy': locator_name_for_strategy(best.get('strategy')),
        'locator_value': best.get('value'),
        'backup_locators': backup,
        'is_unique': bool(best.get('is_unique')),
        'is_stable': bool(best.get('is_unique')) and score_locator(best) >= 60,
        'action_keywords': action_keywords,
        'attributes': attrs,
        'bounds': item.get('bounds') or {},
        'dom_signature': signature,
    }


def build_page_element_payload_from_snapshot(node, item):
    locators = build_locator_candidates(item)
    checked = sorted(locators, key=score_locator, reverse=True)
    best = checked[0] if checked else None
    if not best or not best.get('value'):
        return None

    attrs = item.get('attributes') or {}
    text = compact_text(item.get('text'), 200)
    name = (
        attrs.get('data-page-graph-label')
        or text
        or attrs.get('aria-label')
        or attrs.get('placeholder')
        or attrs.get('title')
        or attrs.get('name')
        or f'{item.get("tag") or "element"}元素'
    )[:240]
    element_type = infer_element_type(item.get('tag'), attrs.get('type'), item.get('role'), text)
    signature = dom_signature(item)
    action_keywords = extract_keywords(name, text, node.title, node.path)
    backup = [
        {'strategy': candidate.get('strategy'), 'value': candidate.get('value'), 'match_count': candidate.get('match_count', 0)}
        for candidate in checked
        if candidate.get('value') != best.get('value')
    ][:5]
    stable_score = score_locator(best)

    return {
        'name': name,
        'role': item.get('role') or '',
        'element_type': element_type,
        'text': text,
        'locator_strategy': locator_name_for_strategy(best.get('strategy')),
        'locator_value': best.get('value'),
        'backup_locators': backup,
        'is_unique': stable_score >= 70,
        'is_stable': stable_score >= 70,
        'action_keywords': action_keywords,
        'attributes': attrs,
        'bounds': item.get('bounds') or {},
        'dom_signature': signature,
    }


def persist_page_element(graph, project, node, payload, sync_element):
    graph_element = UIPageElement.objects.create(
        graph=graph,
        page_node=node,
        project=project,
        name=payload['name'],
        role=payload['role'],
        element_type=payload['element_type'],
        text=payload['text'],
        locator_strategy=payload['locator_strategy'],
        locator_value=payload['locator_value'],
        backup_locators=payload['backup_locators'],
        is_unique=payload['is_unique'],
        is_stable=payload['is_stable'],
        action_keywords=payload['action_keywords'],
        attributes=payload['attributes'],
        bounds=payload['bounds'],
        dom_signature=payload['dom_signature'],
    )

    synced = False
    if sync_element and is_graph_element_safe_to_sync(graph_element):
        element = sync_graph_element_to_element_library(project, node, graph_element)
        graph_element.element = element
        graph_element.save(update_fields=['element', 'updated_at'])
        synced = True

    return graph_element, synced


def is_graph_element_safe_to_sync(graph_element):
    if not graph_element.is_unique or not graph_element.is_stable:
        return False
    locator = graph_element.locator_value or ''
    strategy = normalize_keyword_text(graph_element.locator_strategy or '')
    if not locator or len(locator) > 500:
        return False
    if strategy in {'text', 'placeholder', 'title'}:
        return False
    if STRUCTURAL_LOCATOR_RE.search(locator):
        return False
    if DYNAMIC_TOKEN_RE.search(locator):
        return False
    attrs = graph_element.attributes or {}
    stable_attrs = [
        attrs.get('data-testid'),
        attrs.get('data-test'),
        attrs.get('data-cy'),
        attrs.get('data-qa'),
        attrs.get('name'),
        attrs.get('data-page-graph-label'),
        attrs.get('aria-label'),
    ]
    if any(is_stable_attribute_value(item) for item in stable_attrs):
        return True
    if strategy == 'xpath' and ('form-item' in locator or 'label' in locator):
        return True
    return False


def sync_graph_element_to_element_library(project, node, graph_element):
    strategy = get_locator_strategy(graph_element.locator_strategy)
    group = ensure_graph_element_group(project, node)
    page_name = compact_text(node.title or node.path, 200)
    component_name = compact_text(node.path or (node.metadata or {}).get('function_title') or node.title or '', 100)
    element_name = compact_text(graph_element.name, 200)
    locator_value = compact_text(graph_element.locator_value, 500)
    defaults = {
        'description': f'页面图谱自动同步: {node.title or node.path}',
        'element_type': graph_element.element_type,
        'locator_strategy': strategy,
        'locator_value': locator_value,
        'backup_locators': graph_element.backup_locators,
        'page': page_name,
        'component_name': component_name,
        'group': group,
        'is_unique': graph_element.is_unique,
        'is_visible': True,
        'is_enabled': True,
        'validation_status': 'PENDING',
        'last_validated': None,
        'validation_message': '页面图谱自动同步，需人工验证后再用于正式用例',
    }
    existing = Element.objects.filter(
        project=project,
        page=defaults['page'],
        name=element_name,
    ).first()
    if existing:
        for key, value in defaults.items():
            setattr(existing, key, value)
        existing.save()
        return existing
    return Element.objects.create(project=project, name=element_name, **defaults)


def ensure_graph_element_group(project, node):
    parent, _ = ElementGroup.objects.get_or_create(
        project=project,
        name='页面图谱自动同步',
        parent_group=None,
        defaults={'description': 'Elements synced from UI page graph crawler', 'order': 9000},
    )
    child_name = (node.title or node.path or '未命名页面')[:200]
    child, _ = ElementGroup.objects.get_or_create(
        project=project,
        name=child_name,
        parent_group=parent,
        defaults={'description': node.url, 'order': 0},
    )
    return child


def discover_navigation_links(snapshot, current_url, base_url):
    links = []
    for link in snapshot.get('links') or []:
        href = normalize_url(urljoin(current_url, link.get('href') or ''))
        if not href or not same_origin(href, base_url):
            continue
        if href == normalize_url(current_url):
            continue
        links.append({'href': href, 'text': link.get('text') or ''})
    return links[:80]


def discover_safe_navigation_elements(snapshot, current_url):
    candidates = []
    for item in snapshot.get('elements') or []:
        text = compact_text(item.get('text') or (item.get('attributes') or {}).get('aria-label'), 120)
        if not text or not is_stable_attribute_value(text) or DANGEROUS_TEXT_RE.search(text):
            continue
        role = str(item.get('role') or '').lower()
        tag = str(item.get('tag') or '').lower()
        is_link_like = tag == 'a' or role in {'link', 'menuitem', 'tab'}
        is_button_like = tag == 'button' or role == 'button'
        if not is_link_like and not is_button_like:
            continue
        if is_button_like and not NAVIGATION_TEXT_RE.search(text):
            continue
        candidates_data = build_locator_candidates(item)
        best = sorted(candidates_data, key=score_locator, reverse=True)[0] if candidates_data else None
        if not best:
            continue
        payload = dict(item)
        payload['name'] = text
        payload['locator_strategy'] = locator_name_for_strategy(best.get('strategy'))
        payload['locator_value'] = best.get('value')
        payload['current_url'] = current_url
        candidates.append(payload)
    return candidates[:20]


def click_navigation_candidate(page, item, current_url, base_url, timeout_ms):
    strategy = str(item.get('locator_strategy') or '').lower()
    value = item.get('locator_value') or ''
    if not value:
        return ''
    try:
        page.goto(current_url, wait_until='domcontentloaded', timeout=timeout_ms)
        if strategy == 'xpath':
            locator = page.locator(f'xpath={value}').first
        elif strategy == 'text':
            locator = page.get_by_text(value, exact=True).first
        else:
            locator = page.locator(value).first
        before = normalize_url(page.url)
        locator.click(timeout=3000)
        try:
            page.wait_for_timeout(500)
        except Exception:
            pass
        try:
            page.wait_for_load_state('networkidle', timeout=5000)
        except PlaywrightTimeoutError:
            pass
        after = normalize_url(page.url)
        if after and after != before and same_origin(after, base_url):
            return after
    except Exception:
        return ''
    return ''


def create_page_edge(graph, project, source, target, payload):
    if source.id == target.id:
        return None
    existing = UIPageEdge.objects.filter(
        graph=graph,
        source=source,
        target=target,
        trigger_text=payload.get('trigger_text') or '',
    ).first()
    if existing:
        return existing
    trigger_element = None
    locator_value = payload.get('locator_value') or ''
    if locator_value:
        trigger_element = UIPageElement.objects.filter(
            graph=graph,
            page_node=source,
            locator_value=locator_value,
        ).first()
    return UIPageEdge.objects.create(
        graph=graph,
        project=project,
        source=source,
        target=target,
        trigger_element=trigger_element,
        action_type=payload.get('action_type') or 'click',
        trigger_text=payload.get('trigger_text') or '',
        locator_strategy=payload.get('locator_strategy') or '',
        locator_value=locator_value,
        keywords=payload.get('keywords') or [],
        metadata=payload.get('metadata') or {},
    )


def latest_completed_graph(project):
    return UIPageGraph.objects.filter(project=project, status='completed').order_by('-completed_at', '-created_at').first()


def latest_generation_graph(project):
    completed = latest_completed_graph(project)
    if completed and UIPageNode.objects.filter(graph=completed).exists():
        return completed
    return (
        UIPageGraph.objects.filter(project=project, status__in=['running', 'timeout', 'paused', 'cancelled', 'failed'])
        .annotate(node_total=models.Count('nodes'), edge_total=models.Count('edges'))
        .filter(node_total__gt=0)
        .order_by('-updated_at', '-created_at')
        .first()
    )


def build_page_graph_context(project, source_text='', limit=120):
    graph = latest_generation_graph(project)
    if not graph:
        return ''

    matches = search_graph(project, source_text, graph=graph, limit=limit)
    lines = [
        'Graph usage: when a matching page, path, or element is listed below, generate navigation and element steps from this graph first; copy locator_strategy and locator_value exactly; do not invent another locator unless no graph match exists.',
        f'图谱: {graph.name} pages={graph.summary.get("pages", 0)} elements={graph.summary.get("elements", 0)} edges={graph.summary.get("edges", 0)}',
        '要求: 生成步骤时优先复用下列图谱路径和唯一元素定位器；locator_value 必须原样使用，不要改写动态 XPath。',
    ]
    for item in matches[:limit]:
        if item['kind'] == 'page':
            lines.append(f'- page:{item["title"] or item["path"]} url:{item["url"]} keywords:{",".join(item["keywords"][:8])}')
        elif item['kind'] == 'edge':
            lines.append(
                f'- path:{item["source"]} --点击[{item["trigger_text"]}]--> {item["target"]} '
                f'locator:{item["locator_strategy"]}={item["locator_value"]}'
            )
        else:
            lines.append(
                f'- element page:{item["page"]} name:{item["name"]} type:{item["element_type"]} '
                f'unique:{item["is_unique"]} stable:{item["is_stable"]} '
                f'locator:{item["locator_strategy"]}={item["locator_value"]}'
            )
    return '\n'.join(lines)


def build_page_graph_route_plan(project, source_text='', graph=None, max_paths=5, max_depth=8, target_limit=8):
    graph = graph or latest_generation_graph(project)
    if not graph:
        return {}
    target_nodes = find_graph_target_nodes(project, source_text, graph, limit=target_limit)
    if not target_nodes:
        return {
            'graph_id': graph.id,
            'graph_name': graph.name,
            'graph_status': graph.status,
            'paths': [],
            'target_elements': [],
        }
    entry_nodes = find_graph_entry_nodes(graph, start_url=graph.start_url, limit=5)
    paths = find_navigation_paths(graph, entry_nodes, target_nodes, max_depth=max_depth, max_paths=max_paths)
    target_node_ids = [path.get('target_node_id') for path in paths if path.get('target_node_id')]
    if not target_node_ids:
        target_node_ids = [item['node'].id for item in target_nodes[:max_paths]]
    target_elements = collect_target_page_elements(graph, source_text, target_node_ids, limit=max_paths * 8)
    return {
        'graph_id': graph.id,
        'graph_name': graph.name,
        'graph_status': graph.status,
        'graph_summary': graph.summary or {},
        'paths': paths,
        'target_elements': target_elements,
    }


def build_page_graph_route_context(project, source_text='', graph=None, max_paths=5, max_depth=8):
    return format_page_graph_route_context(
        build_page_graph_route_plan(
            project,
            source_text,
            graph=graph,
            max_paths=max_paths,
            max_depth=max_depth,
        )
    )


def find_graph_entry_nodes(graph, start_url='', limit=5):
    normalized_start = normalize_url(start_url or graph.start_url or '')
    start_route = route_key_for_url(normalized_start)
    nodes = list(
        UIPageNode.objects.filter(graph=graph)
        .annotate(outgoing_count=models.Count('outgoing_edges'))
        .order_by('created_at')[:1000]
    )
    scored = []
    for node in nodes:
        route = node.route_key or route_key_for_url(node.url)
        text = normalize_keyword_text(' '.join([node.title, node.path, route, node.url]))
        score = 0
        if normalized_start and normalize_url(node.url) == normalized_start:
            score += 100
        if start_route and route == start_route:
            score += 80
        if route in {'/', '', '#/', '/#/', '#/'} or any(keyword in text for keyword in ('home', 'homepage', 'dashboard', 'index', '首页', '主页')):
            score += 35
        if int((node.metadata or {}).get('depth') or 0) == 0:
            score += 20
        score += min(int(getattr(node, 'outgoing_count', 0) or 0), 20)
        scored.append((score, node.id, node))
    scored.sort(key=lambda item: (-item[0], item[1]))
    return [item[2] for item in scored[:limit]] or nodes[:limit]


def find_graph_target_nodes(project, query, graph, limit=8):
    tokens = extract_keywords(query, limit=40)
    normalized_query = normalize_keyword_text(query)
    if not normalized_query and not tokens:
        return []

    best = {}

    def add_candidate(node, score, reason, matched_text=''):
        if not node or score <= 0:
            return
        current = best.get(node.id)
        payload = {
            'node': node,
            'score': score,
            'reason': reason,
            'matched_text': compact_text(matched_text, 180),
        }
        if not current or score > current['score']:
            best[node.id] = payload

    for node in UIPageNode.objects.filter(graph=graph).order_by('-updated_at')[:1200]:
        text = graph_node_search_text(node)
        score = score_text_match(normalize_keyword_text(text), normalized_query, tokens)
        add_candidate(node, score, 'page', text)

    elements = UIPageElement.objects.filter(graph=graph).select_related('page_node').order_by('-is_unique', '-is_stable')[:2500]
    for element in elements:
        text = ' '.join([
            element.name,
            element.text,
            element.element_type,
            graph_node_display_title(element.page_node),
            graph_node_search_text(element.page_node),
            element.page_node.path,
            ' '.join(element.action_keywords or []),
        ])
        score = score_text_match(normalize_keyword_text(text), normalized_query, tokens)
        if score > 0:
            score += 4
            if element.is_unique:
                score += 3
            if element.is_stable:
                score += 2
        add_candidate(element.page_node, score, f'element:{element.name}', text)

    edges = UIPageEdge.objects.filter(graph=graph).select_related('source', 'target')[:1500]
    for edge in edges:
        text = ' '.join([
            graph_node_search_text(edge.target, incoming_edge=edge),
            edge.trigger_text,
            graph_node_display_title(edge.source),
            edge.source.path,
            graph_node_display_title(edge.target, incoming_edge=edge),
            edge.target.path,
            ' '.join(edge.keywords or []),
        ])
        score = score_text_match(normalize_keyword_text(text), normalized_query, tokens)
        if score > 0:
            score += 2
            if CREATE_ACTION_RE.search(edge.trigger_text or ''):
                score += 4
        add_candidate(edge.target, score, f'edge:{edge.trigger_text}', text)

    return sorted(best.values(), key=lambda item: (-item['score'], item['node'].id))[:limit]


def find_navigation_paths(graph, entry_nodes, target_nodes, max_depth=8, max_paths=5):
    target_by_id = {item['node'].id: item for item in target_nodes}
    if not entry_nodes or not target_by_id:
        return []
    edges = list(
        UIPageEdge.objects.filter(graph=graph)
        .select_related('source', 'target')
        .order_by('source_id', 'target_id', 'trigger_text')[:5000]
    )
    adjacency = {}
    for edge in edges:
        adjacency.setdefault(edge.source_id, []).append(edge)
    for source_id, source_edges in adjacency.items():
        adjacency[source_id] = sorted(source_edges, key=lambda edge: (0 if edge.locator_value else 1, edge.trigger_text or '', edge.id))

    paths = []
    seen_path_keys = set()
    for entry in entry_nodes:
        queue = deque([(entry, [])])
        visited_depth = {entry.id: 0}
        while queue and len(paths) < max_paths:
            node, path_edges = queue.popleft()
            depth = len(path_edges)
            if node.id in target_by_id:
                path_key = tuple(edge.id for edge in path_edges) or (node.id,)
                if path_key not in seen_path_keys:
                    seen_path_keys.add(path_key)
                    target = target_by_id[node.id]
                    paths.append(format_navigation_path(entry, target, path_edges))
                if len(paths) >= max_paths:
                    break
            if depth >= max_depth:
                continue
            for edge in adjacency.get(node.id, [])[:120]:
                next_depth = depth + 1
                if visited_depth.get(edge.target_id, max_depth + 1) <= next_depth:
                    continue
                visited_depth[edge.target_id] = next_depth
                queue.append((edge.target, path_edges + [edge]))
    if not paths:
        paths = find_partial_navigation_paths(graph, target_nodes, edges, max_depth=max_depth, max_paths=max_paths)
    return sorted(paths, key=lambda item: (-item.get('score', 0), len(item.get('steps') or []), item.get('target_page') or ''))[:max_paths]


def find_partial_navigation_paths(graph, target_nodes, edges, max_depth=8, max_paths=5):
    incoming = {}
    node_by_id = {}
    for edge in edges:
        incoming.setdefault(edge.target_id, []).append(edge)
        node_by_id[edge.source_id] = edge.source
        node_by_id[edge.target_id] = edge.target
    paths = []
    seen_path_keys = set()
    for target_candidate in target_nodes:
        target_node = target_candidate['node']
        queue = deque([(target_node, [])])
        visited = {target_node.id}
        while queue and len(paths) < max_paths:
            node, reversed_edges = queue.popleft()
            if reversed_edges:
                path_edges = list(reversed(reversed_edges))
                path_key = tuple(edge.id for edge in path_edges)
                if path_key not in seen_path_keys:
                    seen_path_keys.add(path_key)
                    entry_node = path_edges[0].source
                    path = format_navigation_path(entry_node, target_candidate, path_edges)
                    path['path_scope'] = 'partial'
                    paths.append(path)
                    break
            if len(reversed_edges) >= max_depth:
                continue
            for edge in incoming.get(node.id, [])[:120]:
                if edge.source_id in visited:
                    continue
                visited.add(edge.source_id)
                queue.append((edge.source, reversed_edges + [edge]))
    return paths[:max_paths]


def format_navigation_path(entry_node, target_candidate, path_edges):
    target_node = target_candidate['node']
    steps = []
    for index, edge in enumerate(path_edges, start=1):
        steps.append({
            'step': index,
            'source_page': graph_node_display_title(edge.source),
            'target_page': graph_node_display_title(edge.target, incoming_edge=edge),
            'action_type': edge.action_type or 'click',
            'trigger_text': edge.trigger_text or '',
            'locator_strategy': edge.locator_strategy or '',
            'locator_value': edge.locator_value or '',
        })
    return {
        'entry_node_id': entry_node.id,
        'entry_page': graph_node_display_title(entry_node),
        'target_node_id': target_node.id,
        'target_page': graph_node_display_title(target_node, incoming_edge=path_edges[-1] if path_edges else None),
        'target_url': target_node.url,
        'target_reason': target_candidate.get('reason') or '',
        'score': max(0, int(target_candidate.get('score') or 0) - len(steps)),
        'steps': steps,
    }


def collect_target_page_elements(graph, query, target_node_ids, limit=40):
    if not target_node_ids:
        return []
    tokens = extract_keywords(query, limit=40)
    normalized_query = normalize_keyword_text(query)
    elements = []
    queryset = (
        UIPageElement.objects.filter(graph=graph, page_node_id__in=target_node_ids)
        .select_related('page_node')
        .order_by('-is_unique', '-is_stable', 'name')[:800]
    )
    seen = set()
    for element in queryset:
        text = normalize_keyword_text(' '.join([
            element.name,
            element.text,
            element.element_type,
            graph_node_display_title(element.page_node),
            graph_node_search_text(element.page_node),
            element.page_node.path,
            ' '.join(element.action_keywords or []),
        ]))
        score = score_text_match(text, normalized_query, tokens)
        if element.is_unique:
            score += 3
        if element.is_stable:
            score += 2
        key = (element.page_node_id, element.locator_strategy, element.locator_value)
        if key in seen:
            continue
        seen.add(key)
        if score <= 1 and not (element.is_unique and element.is_stable):
            continue
        elements.append({
            'score': score,
            'page': graph_node_display_title(element.page_node),
            'name': element.name,
            'element_type': element.element_type,
            'locator_strategy': element.locator_strategy,
            'locator_value': element.locator_value,
            'is_unique': element.is_unique,
            'is_stable': element.is_stable,
        })
    return sorted(elements, key=lambda item: (-item['score'], item['page'], item['name']))[:limit]


def format_page_graph_route_context(plan):
    if not plan:
        return ''
    lines = [
        '【页面图谱路径规划 - 强约束】',
        f'图谱: {plan.get("graph_name")} id={plan.get("graph_id")} status={plan.get("graph_status")}',
        '使用规则: 如果推荐路径命中当前用例目标，必须先按推荐路径顺序生成导航步骤；每个导航步骤必须原样复制 locator_strategy 和 locator_value；到达目标页面后，优先复用目标页面可用元素。',
    ]
    paths = plan.get('paths') or []
    if not paths:
        lines.append('未找到从入口页到目标页的完整推荐路径；可以继续使用下方目标页面元素和普通图谱上下文，但必须避免编造定位器。')
    for index, path in enumerate(paths[:5], start=1):
        lines.append(
            f'推荐路径 {index}: scope={path.get("path_scope") or "full"} entry={path.get("entry_page")} -> target={path.get("target_page")} '
            f'score={path.get("score")} reason={path.get("target_reason")}'
        )
        steps = path.get('steps') or []
        if not steps:
            lines.append('  0. 当前入口已是目标页面，无需额外导航。')
        for step in steps:
            lines.append(
                f'  {step.get("step")}. 在[{step.get("source_page")}] {step.get("action_type") or "click"} '
                f'[{step.get("trigger_text") or step.get("target_page")}] -> [{step.get("target_page")}] '
                f'locator:{step.get("locator_strategy")}={step.get("locator_value")}'
            )
    target_elements = plan.get('target_elements') or []
    if target_elements:
        lines.append('目标页面可用元素:')
        for element in target_elements[:40]:
            lines.append(
                f'- page:{element.get("page")} element:{element.get("name")} type:{element.get("element_type")} '
                f'unique:{element.get("is_unique")} stable:{element.get("is_stable")} '
                f'locator:{element.get("locator_strategy")}={element.get("locator_value")}'
            )
    return '\n'.join(lines)


def search_graph(project, query, graph=None, limit=80):
    graph = graph or latest_generation_graph(project)
    if not graph:
        return []
    tokens = extract_keywords(query, limit=40)
    normalized_query = normalize_keyword_text(query)

    results = []
    for node in UIPageNode.objects.filter(graph=graph).order_by('path')[:500]:
        display_title = graph_node_display_title(node)
        text = normalize_keyword_text(graph_node_search_text(node))
        score = score_text_match(text, normalized_query, tokens)
        if score > 0 or not normalized_query:
            results.append({
                'kind': 'page',
                'score': score,
                'id': node.id,
                'title': display_title,
                'raw_title': node.title,
                'path': node.path,
                'url': node.url,
                'keywords': node.keywords or [],
            })

    for edge in UIPageEdge.objects.filter(graph=graph).select_related('source', 'target')[:1000]:
        source_title = graph_node_display_title(edge.source)
        target_title = graph_node_display_title(edge.target, incoming_edge=edge)
        text = normalize_keyword_text(' '.join([
            graph_node_search_text(edge.target, incoming_edge=edge),
            edge.trigger_text,
            source_title,
            target_title,
            ' '.join(edge.keywords or []),
        ]))
        score = score_text_match(text, normalized_query, tokens) + 1
        if score > 1 or not normalized_query:
            results.append({
                'kind': 'edge',
                'score': score,
                'id': edge.id,
                'source': source_title,
                'target': target_title,
                'trigger_text': edge.trigger_text,
                'locator_strategy': edge.locator_strategy,
                'locator_value': edge.locator_value,
                'keywords': edge.keywords or [],
            })

    for element in UIPageElement.objects.filter(graph=graph).select_related('page_node').order_by('-is_unique', '-is_stable')[:2000]:
        page_title = graph_node_display_title(element.page_node)
        text = normalize_keyword_text(' '.join([
            element.name,
            element.text,
            page_title,
            graph_node_search_text(element.page_node),
            element.page_node.path,
            ' '.join(element.action_keywords or []),
        ]))
        score = score_text_match(text, normalized_query, tokens) + (4 if element.is_unique else 0) + (2 if element.is_stable else 0)
        if score > 2 or not normalized_query:
            results.append({
                'kind': 'element',
                'score': score,
                'id': element.id,
                'element_id': element.element_id,
                'page': page_title,
                'name': element.name,
                'element_type': element.element_type,
                'locator_strategy': element.locator_strategy,
                'locator_value': element.locator_value,
                'is_unique': element.is_unique,
                'is_stable': element.is_stable,
                'keywords': element.action_keywords or [],
            })

    return sorted(results, key=lambda item: (-item['score'], item['kind']))[:limit]


def score_text_match(text, normalized_query, tokens):
    if not normalized_query:
        return 1
    score = 0
    if normalized_query and normalized_query in text:
        score += 10
    for token in tokens:
        normalized = normalize_keyword_text(token)
        if normalized and normalized in text:
            score += 2 + min(text.count(normalized), 3)
    return score
