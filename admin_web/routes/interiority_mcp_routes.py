"""Authenticated, request-isolated HTTP transport for the M3 MCP adapter."""
from __future__ import annotations

import logging
import json
import asyncio

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

router = APIRouter(tags=["interiority-mcp"])
logger = logging.getLogger(__name__)
_db = None
MAX_MCP_REQUEST_BYTES = 1024 * 1024


def init_interiority_mcp_routes(db):
    """Bind the database and prepare its schema/indexes once, at startup.

    Requests never run DDL or backfills: reads stay free of writes.
    """
    global _db
    from engines.interiority_storage import prepare_interiority_storage
    _db = db
    prepare_interiority_storage(db)


def _authenticate(request: Request):
    from engines.transport_identity import admit_transport_request

    authorization = request.headers.get("authorization", "")
    scheme, separator, secret = authorization.partition(" ")
    if scheme.lower() != "bearer" or not separator or not secret or secret.strip() != secret or _db is None:
        raise ValueError("unauthorized")
    try:
        # Authentication is a read/verify sequence over one shared SQLite
        # connection. Keep credential lookup and Relation ownership checks in
        # one guarded snapshot while other HTTP workers use that connection.
        from core.db.db_lock import db_lock
        with db_lock(_db):
            identity = admit_transport_request(
                _db, credential=secret, claimed_instance=None,
                claimed_participant=None, claimed_relation_id=None,
            )
    except Exception as exc:
        raise ValueError("unauthorized") from exc
    return secret, identity


def _rpc_error(request_id, code, message):
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


@router.post("/mcp")
async def mcp_post(request: Request):
    try:
        credential, identity = await asyncio.to_thread(_authenticate, request)
    except ValueError:
        return JSONResponse({"error": "Unauthorized"}, status_code=401)
    try:
        content_length = request.headers.get("content-length")
        if content_length is not None:
            try:
                parsed_length = int(content_length)
            except (TypeError, ValueError):
                return JSONResponse(_rpc_error(None, -32600, "Invalid Request"), status_code=200)
            if parsed_length < 0:
                return JSONResponse(_rpc_error(None, -32600, "Invalid Request"), status_code=200)
            if parsed_length > MAX_MCP_REQUEST_BYTES:
                return JSONResponse(_rpc_error(None, -32600, "Request too large"), status_code=413)
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > MAX_MCP_REQUEST_BYTES:
                return JSONResponse(_rpc_error(None, -32600, "Request too large"), status_code=413)
            body.extend(chunk)
        message = json.loads(body)
    except Exception:
        return JSONResponse(_rpc_error(None, -32700, "Parse error"), status_code=200)
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0" or not isinstance(message.get("method"), str):
        return JSONResponse(_rpc_error(message.get("id") if isinstance(message, dict) else None, -32600, "Invalid Request"), status_code=200)
    method = message["method"]
    params = message.get("params", {})
    if params is None:
        params = {}
    if not isinstance(params, dict):
        return JSONResponse(_rpc_error(message.get("id"), -32602, "Invalid params"), status_code=200)
    if message.get("id") is None and method.startswith("notifications/"):
        return JSONResponse({}, status_code=202)
    if method not in {"tools/call", "initialize", "notifications/initialized", "ping", "tools/list"}:
        return JSONResponse(_rpc_error(message.get("id"), -32601, "Method not found"), status_code=200)
    if method == "tools/call":
        arguments = params.get("arguments", {})
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            return JSONResponse(_rpc_error(message.get("id"), -32602, "Invalid params"), status_code=200)
        claims = identity.claims()
        if any(key in arguments and arguments[key] != claims[key] for key in claims):
            return JSONResponse(_rpc_error(message.get("id"), -32602, "Invalid params"), status_code=200)
        # conversation.compose deliberately accepts no caller supplied identity
        # fields; its adapter derives scope from the admitted credential.
        # Keep the existing claim consistency check above, and preserve claim
        # injection for every other tool.
        if params.get("name") != "conversation.compose":
            arguments = {**arguments, **claims}
    else:
        arguments = {}
    def _dispatch():
        from engines.interiority_circuit import InteriorityCircuit
        from engines.interiority_mcp_adapter import InteriorityMCPAdapter
        from engines.interiority_voice_config import configured_voice_generator
        voice_generator = configured_voice_generator(isolated=True)
        circuit = InteriorityCircuit(_db, voice_generator, agent_instance=identity.agent_instance)
        adapter = InteriorityMCPAdapter(_db, circuit, credential)
        if method == "tools/call":
            return adapter.handle({**message, "params": {**params, "arguments": arguments}})
        return adapter.handle(message)

    try:
        try:
            response = await asyncio.to_thread(_dispatch)
        except (ValueError, ImportError, AttributeError):
            logger.warning("MCP voice generator configuration is invalid")
            response = _rpc_error(message.get("id"), -32603, "Server configuration error")
    except ValueError:
        response = _rpc_error(message.get("id"), -32602, "Invalid params")
    except Exception as exc:
        logger.warning("MCP request failed (%s)", type(exc).__name__)
        response = _rpc_error(message.get("id"), -32603, "Internal error")
    if response is None:
        return JSONResponse({}, status_code=202)
    return JSONResponse(response, status_code=200)
