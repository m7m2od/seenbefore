"""One model call: system + user text in, a JSON dict out. Every call writes one row to our log.

  llm.ask("investigator:shop-a", conversation_id, "You are ...", "Shape: ...") -> {"verdict": ...}
"""
import json, os, time, urllib.error, urllib.request
import store

MODEL = "gpt-4.1-mini"
IN_PRICE, OUT_PRICE = 0.40 / 1e6, 1.60 / 1e6     # dollars per token for gpt-4.1-mini (OpenAI list price)
DAILY_MAX = int(os.environ.get("LLM_DAILY_MAX", "500"))


def key():
    """The OpenAI key from env, else from the .env file next to this file. Never printed or logged."""
    if os.environ.get("OPENAI_API_KEY"):
        return os.environ["OPENAI_API_KEY"]
    for line in open(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")):
        if line.startswith("OPENAI_API_KEY="):
            return line.split("=", 1)[1].strip().strip('"')
    raise RuntimeError("no OPENAI_API_KEY")


def calls_today():
    since = time.time() - time.time() % 86400      # midnight UTC
    return store.db().execute("SELECT COUNT(*) FROM log WHERE kind='llm' AND ts >= ?", (since,)).fetchone()[0]


def ask(agent, conversation, system, user):
    """Ask the model; return its JSON reply as a dict. Raises on failure or when the daily budget is used up."""
    prompt = {"system": system, "user": user}
    if calls_today() >= DAILY_MAX:
        store.log(conversation, agent, "llm", MODEL, prompt, "daily budget used up", ok=0)
        raise RuntimeError(f"daily LLM budget used up ({DAILY_MAX} calls)")
    body = {"model": MODEL, "temperature": 0, "response_format": {"type": "json_object"},
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
    t = time.perf_counter()
    try:                                            # a missing key is a failed call too, and is logged
        req = urllib.request.Request("https://api.openai.com/v1/chat/completions", json.dumps(body).encode(),
                                     headers={"Authorization": f"Bearer {key()}", "Content-Type": "application/json"})
        reply = json.load(urllib.request.urlopen(req, timeout=30))
        text = reply["choices"][0]["message"]["content"]
        answer = json.loads(text)
    except Exception as e:
        why = f"{e} {e.read().decode()[:300]}" if isinstance(e, urllib.error.HTTPError) else repr(e)
        store.log(conversation, agent, "llm", MODEL, prompt, why, (time.perf_counter() - t) * 1000, ok=0)
        raise RuntimeError(f"LLM call failed: {why}") from None
    used = reply.get("usage", {})
    tin, tout = used.get("prompt_tokens", 0), used.get("completion_tokens", 0)
    store.log(conversation, agent, "llm", MODEL, prompt, text, (time.perf_counter() - t) * 1000,
              tokens_in=tin, tokens_out=tout, cost=tin * IN_PRICE + tout * OUT_PRICE)
    return answer
