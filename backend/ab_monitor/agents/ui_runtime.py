from __future__ import annotations

import json
from typing import Any

from .network import fetch_public_bytes
from .ui_schema import MAX_UI_STREAM_CHARS

MAX_AGENT_UI_IMAGE_BYTES = 4 * 1024 * 1024
_IMAGE_TYPES = ("image/png", "image/jpeg", "image/webp", "image/gif", "image/avif")


def fetch_agent_ui_image(url: str, *, proxy: str | None) -> tuple[bytes, str]:
    _final_url, content_type, content = fetch_public_bytes(
        url,
        max_bytes=MAX_AGENT_UI_IMAGE_BYTES,
        accepted_types=_IMAGE_TYPES,
        max_redirects=3,
        proxy=proxy,
    )
    return content, content_type


def sandbox_html(html: str, *, run_id: str, node_id: str) -> str:
    identity = json.dumps(
        {"source": "aniplayer-agent-ui", "runId": run_id, "nodeId": node_id}, ensure_ascii=False
    ).replace("<", "\\u003c").replace(">", "\\u003e")
    return f"""<!doctype html>
<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<style>html,body{{margin:0;min-height:100%;font:14px/1.5 system-ui,sans-serif;color:#17212b;background:transparent}}*{{box-sizing:border-box}}</style>
<script>
(() => {{
  const identity = {identity};
  const send = (type, payload = {{}}) => parent.postMessage({{...identity, type, ...payload}}, "*");
  const state = {{}};
  window.AgentUI = {{
    getState: () => ({{...state}}),
    setState: (patch) => {{ if (patch && typeof patch === "object") Object.assign(state, patch); send("state", {{state: {{...state}}}}); }},
    action: (action) => send("action", {{action}})
  }};
  document.addEventListener("click", (event) => {{
    const target = event.target.closest?.("[data-agent-action]");
    if (!target) return;
    try {{ send("action", {{action: JSON.parse(target.getAttribute("data-agent-action"))}}); }} catch {{}}
  }});
  window.addEventListener("message", (event) => {{
    if (event.source !== parent || event.data?.source !== "aniplayer-agent-host" || event.data?.runId !== identity.runId || event.data?.nodeId !== identity.nodeId) return;
    if (event.data.type === "state" && event.data.state && typeof event.data.state === "object") Object.assign(state, event.data.state);
  }});
  const notifyReady = () => send("ready");
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", notifyReady, {{ once: true }});
  else notifyReady();
}})();
</script>
</head><body>{html}</body></html>"""


def sandbox_headers() -> dict[str, str]:
    return {
        "Content-Security-Policy": (
            "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
            "img-src data: blob:; font-src data:; media-src data: blob:; connect-src 'none'; "
            "frame-src 'none'; object-src 'none'; base-uri 'none'; form-action 'none'; sandbox allow-scripts"
        ),
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "no-store",
    }


def public_ui_stream(execution: Any) -> dict[str, Any]:
    if not isinstance(execution, dict):
        return {}
    stream = execution.get("ui_stream")
    if not isinstance(stream, dict) or stream.get("tool") != "render_ui":
        return {}
    arguments = stream.get("arguments")
    return {"tool": "render_ui", "arguments": arguments[:MAX_UI_STREAM_CHARS]} if isinstance(arguments, str) else {}
