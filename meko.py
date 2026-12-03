"""Smallest Meko client: call any Meko MCP tool over HTTP. Every call writes one row to our log.

  meko.call("memory_search", datapack_id=..., query="latency goes up ...")
"""
import json, os, subprocess, time, urllib.request
import store

URL = os.environ.get("MEKO_URL", "http://127.0.0.1:7777/mcp")
TOKEN = os.environ.get("MEKO_TOKEN") or subprocess.run(
    ["meko", "token"], capture_output=True, text=True).stdout.strip()


class MekoError(Exception):
    pass


def call(tool, **args):
    """Run one Meko tool. Returns its JSON reply. Logs input, output, ms and ok, also on failure."""
    t = time.perf_counter()
    try:
        data = _call(tool, args)
    except Exception as e:
        store.log(args.get("conversation_id"), args.get("agent_id"), "meko", tool, args, repr(e),
                  (time.perf_counter() - t) * 1000, ok=0)
        raise
    store.log(args.get("conversation_id"), args.get("agent_id"), "meko", tool, args, data,
              (time.perf_counter() - t) * 1000)
    return data


def _call(tool, args):
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": args}}
    req = urllib.request.Request(URL, json.dumps(body).encode(), method="POST", headers={
        "Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream"})
    reply = json.load(urllib.request.urlopen(req, timeout=60))
    if "error" in reply:
        raise MekoError(f"{tool}: {reply['error']}")
    text = reply["result"]["content"][0]["text"]
    try:
        data = json.loads(text)
    except ValueError:
        raise MekoError(f"{tool}: {text}")
    if isinstance(data, dict) and data.get("error"):
        raise MekoError(f"{tool}: {data['error']} {data.get('detail', '')}")
    return data


_conversation = None


def conversation():
    """One Meko conversation per run. Most tools refuse to work without a conversation_id."""
    global _conversation
    if _conversation is None:
        _conversation = call("conversation_create", title="seenbefore", agent_id="seenbefore")["id"]
    return _conversation


def datapack(name):
    """Return the id of the datapack with this exact name, creating it if needed."""
    for d in call("datapack_list", query=name, conversation_id=conversation()):  # a bare list
        if d["datapack_name"] == name:
            return d["datapack_id"]
    return call("datapack_create", name=name, conversation_id=conversation())["datapack_id"]
