from __future__ import annotations

import os
import time
from typing import Any, Dict, List

import httpx
from fastapi import APIRouter
from fastapi.responses import JSONResponse


router = APIRouter(prefix="/internal", tags=["internal-debug"])


@router.post("/debug/browser-endpoint")
async def debug_browser_endpoint(payload: Dict[str, Any] | None = None) -> JSONResponse:
    """Try to discover the HTTP endpoint for browser.evaluate.

    Best-effort diagnostic: tries likely paths/body shapes and returns all attempts.
    """
    payload = payload or {}
    base_url = (
        os.getenv("OPENCODE_WEB_URL")
        or os.getenv("OPEN_CODE_WEB_URL")
        or os.getenv("BASE_URL")
        or ""
    )
    if not base_url:
        base_url = f"http://{os.getenv('HOST', '127.0.0.1')}:{os.getenv('PORT', '8000')}"

    candidates = [
        "/browser/evaluate",
        "/browser/evaluateJs",
        "/browser/execute",
        "/api/browser/evaluate",
        "/api/browser/execute",
        "/opencode/browser/evaluate",
        "/v1/browser/evaluate",
    ]

    script = payload.get("script", "return {ok:true, t:Date.now()};")
    bodies: List[Dict[str, Any]] = [
        {"script": script, "tabID": payload.get("tabID")},
        {"code": script, "tabID": payload.get("tabID")},
        {"tabID": payload.get("tabID"), "script": script},
        {"tabID": payload.get("tabID"), "code": script},
        {"script": script, "tab_id": payload.get("tabID") or payload.get("tab_id")},
    ]

    headers = {"content-type": "application/json"}
    results: List[Dict[str, Any]] = []

    async with httpx.AsyncClient(timeout=8.0, follow_redirects=True) as client:
        for path in candidates:
            url = base_url.rstrip("/") + path
            for body in bodies:
                body2 = {k: v for k, v in body.items() if v is not None}
                t0 = time.time()
                try:
                    r = await client.post(url, json=body2, headers=headers)
                    results.append({
                        "url": url,
                        "status": r.status_code,
                        "dt_s": round(time.time() - t0, 3),
                        "resp": r.text[:4000],
                        "sent_body": body2,
                    })
                except Exception as e:  # noqa: BLE001
                    results.append({
                        "url": url,
                        "error": str(e),
                        "dt_s": round(time.time() - t0, 3),
                        "sent_body": body2,
                    })

    return JSONResponse({
        "base_url": base_url,
        "payload": payload,
        "results": results,
    })
