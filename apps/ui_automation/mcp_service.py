import asyncio
import json
import logging
import re
from contextlib import asynccontextmanager
from copy import deepcopy

import requests
from django.core.exceptions import ValidationError

from .models import ExternalMCPServer

logger = logging.getLogger(__name__)

DEFAULT_MCP_CONTEXT_CHARS = 12000
DEFAULT_SEARCH_TOOL = 'search'
KEYWORD_RE = re.compile(r'[A-Za-z][A-Za-z0-9_\-]{1,40}|[\u4e00-\u9fff]{2,12}')


def extract_mcp_query_keywords(source_text, limit=20):
    text = str(source_text or '')
    seen = set()
    keywords = []
    for match in KEYWORD_RE.finditer(text):
        keyword = match.group(0).strip()
        normalized = keyword.lower()
        if not keyword or normalized in seen:
            continue
        seen.add(normalized)
        keywords.append(keyword)
        if len(keywords) >= limit:
            break
    return keywords


def build_mcp_query(source_text, keywords=None, max_chars=1200):
    text = compact_text(source_text, max_chars)
    keywords = keywords or extract_mcp_query_keywords(source_text)
    if keywords:
        return f'keywords: {", ".join(keywords)}\ncase:\n{text}'
    return text


def resolve_mcp_servers(project, server_ids=None, include_in_ui_generation=True):
    queryset = ExternalMCPServer.objects.filter(project=project, is_active=True)
    if include_in_ui_generation:
        queryset = queryset.filter(include_in_ui_generation=True)
    if server_ids:
        queryset = queryset.filter(id__in=server_ids)
    return list(queryset.order_by('name')[:10])


def retrieve_mcp_generation_context(project, source_text, server_ids=None, enabled=True):
    if not enabled:
        return {
            'context': '',
            'keywords': [],
            'results': [],
            'warnings': ['MCP knowledge retrieval disabled for this generation request.'],
        }

    servers = resolve_mcp_servers(project, server_ids=server_ids)
    keywords = extract_mcp_query_keywords(source_text)
    if not servers:
        return {
            'context': '',
            'keywords': keywords,
            'results': [],
            'warnings': ['No active external MCP knowledge server is configured for this project.'],
        }

    query = build_mcp_query(source_text, keywords=keywords)
    results = []
    warnings = []
    for server in servers:
        try:
            result = call_mcp_search_server(server, query, keywords=keywords, source_text=source_text)
            if result.get('content'):
                results.append(result)
            else:
                warnings.append(f'MCP server "{server.name}" returned empty knowledge context.')
        except Exception as exc:
            logger.warning('External MCP retrieval failed for server %s: %s', server.id, exc, exc_info=True)
            warnings.append(f'MCP server "{server.name}" failed: {exc}')

    return {
        'context': format_mcp_generation_context(results, max_chars=DEFAULT_MCP_CONTEXT_CHARS),
        'keywords': keywords,
        'results': results,
        'warnings': warnings,
    }


def call_mcp_search_server(server, query, keywords=None, source_text=''):
    transport = str(server.transport or '').strip()
    if transport in {'streamable_http', 'sse', 'stdio'}:
        return run_async_mcp_call(server, query, keywords=keywords, source_text=source_text)
    if transport == 'http_jsonrpc':
        return call_http_jsonrpc_mcp(server, query, keywords=keywords, source_text=source_text)
    raise ValidationError(f'Unsupported MCP transport: {server.transport}')


def run_async_mcp_call(server, query, keywords=None, source_text=''):
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(call_official_mcp_client(server, query, keywords=keywords, source_text=source_text))
    else:
        return run_async_in_new_loop(server, query, keywords=keywords, source_text=source_text)


def run_async_in_new_loop(server, query, keywords=None, source_text=''):
    result = {}
    error = None

    def target():
        nonlocal result, error
        try:
            result = asyncio.run(call_official_mcp_client(server, query, keywords=keywords, source_text=source_text))
        except Exception as exc:
            error = exc

    import threading

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    thread.join(timeout=max(5, int(server.timeout_seconds or 30)) + 5)
    if thread.is_alive():
        raise TimeoutError(f'MCP call timed out after {server.timeout_seconds or 30} seconds')
    if error:
        raise error
    return result


async def call_official_mcp_client(server, query, keywords=None, source_text=''):
    try:
        from mcp import ClientSession
        from mcp.client.sse import sse_client
        from mcp.client.stdio import StdioServerParameters, stdio_client
        from mcp.client.streamable_http import streamablehttp_client
    except Exception as exc:
        raise ValidationError(f'MCP Python client is unavailable: {exc}')

    headers = normalize_headers(server.headers)
    timeout = max(1, int(server.timeout_seconds or 30))

    if server.transport == 'streamable_http':
        if not server.endpoint_url:
            raise ValidationError('MCP streamable_http server requires endpoint_url')
        context_manager = streamablehttp_client(
            server.endpoint_url,
            headers=headers,
            timeout=timeout,
            sse_read_timeout=timeout,
        )
    elif server.transport == 'sse':
        if not server.endpoint_url:
            raise ValidationError('MCP SSE server requires endpoint_url')
        context_manager = sse_client(
            server.endpoint_url,
            headers=headers,
            timeout=timeout,
            sse_read_timeout=timeout,
        )
    elif server.transport == 'stdio':
        if not server.command:
            raise ValidationError('MCP stdio server requires command')
        parameters = StdioServerParameters(
            command=server.command,
            args=[str(item) for item in (server.args or [])],
            env={str(k): str(v) for k, v in (server.env or {}).items()} or None,
        )
        context_manager = stdio_client(parameters)
    else:
        raise ValidationError(f'Unsupported official MCP transport: {server.transport}')

    async with normalize_mcp_client_context(context_manager) as streams:
        read_stream, write_stream = streams[0], streams[1]
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            tool_name = str(server.search_tool_name or DEFAULT_SEARCH_TOOL).strip() or DEFAULT_SEARCH_TOOL
            arguments = build_tool_arguments(server, query, keywords=keywords, source_text=source_text)
            response = await session.call_tool(tool_name, arguments)
            return {
                'server_id': server.id,
                'server_name': server.name,
                'transport': server.transport,
                'tool_name': tool_name,
                'arguments': redact_argument_values(arguments),
                'content': compact_text(extract_mcp_tool_result_text(response), server.max_context_chars),
            }


@asynccontextmanager
async def normalize_mcp_client_context(context_manager):
    async with context_manager as value:
        yield value


def call_http_jsonrpc_mcp(server, query, keywords=None, source_text=''):
    if not server.endpoint_url:
        raise ValidationError('MCP HTTP JSON-RPC server requires endpoint_url')
    tool_name = str(server.search_tool_name or DEFAULT_SEARCH_TOOL).strip() or DEFAULT_SEARCH_TOOL
    arguments = build_tool_arguments(server, query, keywords=keywords, source_text=source_text)
    payload = {
        'jsonrpc': '2.0',
        'id': 'ui-generation-search',
        'method': 'tools/call',
        'params': {
            'name': tool_name,
            'arguments': arguments,
        },
    }
    response = requests.post(
        server.endpoint_url,
        headers={**normalize_headers(server.headers), 'Content-Type': 'application/json'},
        json=payload,
        timeout=max(1, int(server.timeout_seconds or 30)),
    )
    if response.status_code >= 400:
        raise ValidationError(f'HTTP {response.status_code}: {response.text[:500]}')
    data = response.json()
    if data.get('error'):
        raise ValidationError(json.dumps(data.get('error'), ensure_ascii=False)[:500])
    return {
        'server_id': server.id,
        'server_name': server.name,
        'transport': server.transport,
        'tool_name': tool_name,
        'arguments': redact_argument_values(arguments),
        'content': compact_text(extract_jsonrpc_result_text(data.get('result')), server.max_context_chars),
    }


def build_tool_arguments(server, query, keywords=None, source_text=''):
    template = deepcopy(server.tool_arguments_template or {})
    if not template:
        template = {'query': '{query}', 'limit': '{limit}'}
    values = {
        'query': query,
        'keywords': keywords or [],
        'keywords_csv': ', '.join(keywords or []),
        'source_text': source_text,
        'limit': max(1, int(server.result_limit or 5)),
    }
    return render_template_value(template, values)


def render_template_value(value, values):
    if isinstance(value, str):
        rendered = value
        for key, replacement in values.items():
            placeholder = '{' + key + '}'
            if placeholder not in rendered:
                continue
            if isinstance(replacement, (list, dict)):
                replacement = json.dumps(replacement, ensure_ascii=False)
            rendered = rendered.replace(placeholder, str(replacement))
        return rendered
    if isinstance(value, list):
        return [render_template_value(item, values) for item in value]
    if isinstance(value, dict):
        return {key: render_template_value(item, values) for key, item in value.items()}
    return value


def normalize_headers(headers):
    return {str(key): str(value) for key, value in (headers or {}).items() if key and value is not None}


def redact_argument_values(arguments):
    def redact(value):
        if isinstance(value, dict):
            return {
                key: ('***' if re.search(r'(token|secret|password|key|authorization)', str(key), re.I) else redact(item))
                for key, item in value.items()
            }
        if isinstance(value, list):
            return [redact(item) for item in value]
        return value

    return redact(arguments)


def extract_mcp_tool_result_text(response):
    parts = []
    structured = getattr(response, 'structuredContent', None)
    if structured:
        parts.append(json.dumps(structured, ensure_ascii=False, default=str))
    for item in getattr(response, 'content', None) or []:
        item_type = getattr(item, 'type', '')
        if item_type == 'text' and getattr(item, 'text', ''):
            parts.append(item.text)
        elif hasattr(item, 'model_dump'):
            dumped = item.model_dump(exclude_none=True)
            if dumped:
                parts.append(json.dumps(dumped, ensure_ascii=False, default=str))
        else:
            parts.append(str(item))
    return '\n'.join(part for part in parts if part).strip()


def extract_jsonrpc_result_text(result):
    if result is None:
        return ''
    if isinstance(result, str):
        return result
    if isinstance(result, dict):
        content = result.get('content')
        if isinstance(content, list):
            parts = []
            for item in content:
                if isinstance(item, dict) and item.get('type') == 'text':
                    parts.append(str(item.get('text') or ''))
                else:
                    parts.append(json.dumps(item, ensure_ascii=False, default=str))
            return '\n'.join(part for part in parts if part)
        if result.get('structuredContent'):
            return json.dumps(result.get('structuredContent'), ensure_ascii=False, default=str)
    return json.dumps(result, ensure_ascii=False, default=str)


def format_mcp_generation_context(results, max_chars=DEFAULT_MCP_CONTEXT_CHARS):
    if not results:
        return ''
    lines = [
        '[External MCP knowledge context]',
        'Use this context to understand the test case business intent, field rules, terminology, prerequisites, test data rules, and expected assertions before generating UI automation steps.',
        'Do not invent facts that are not present in MCP knowledge, page graph context, existing elements, or the original test case.',
    ]
    for index, result in enumerate(results, start=1):
        lines.append(
            f'## Source {index}: {result.get("server_name")} '
            f'transport={result.get("transport")} tool={result.get("tool_name")}'
        )
        lines.append(str(result.get('content') or '').strip())
    return compact_text('\n'.join(lines), max_chars)


def compact_text(value, max_chars=4000):
    text = re.sub(r'\s+\n', '\n', str(value or '')).strip()
    text = re.sub(r'\n{3,}', '\n\n', text)
    if len(text) <= max_chars:
        return text
    return text[:max_chars].rsplit('\n', 1)[0].strip()
