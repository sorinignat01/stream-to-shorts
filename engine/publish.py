"""Pubblicazione tramite Post for Me (https://api.postforme.dev): un'API per tutti i social."""
import requests

API = "https://api.postforme.dev/v1"


def _headers(cfg):
    key = cfg.get("postforme", {}).get("api_key")
    if not key:
        raise RuntimeError("the Post for Me API key is missing (Settings)")
    return {"Authorization": f"Bearer {key}"}


def list_accounts(cfg):
    r = requests.get(f"{API}/social-accounts", headers=_headers(cfg), timeout=30)
    r.raise_for_status()
    data = r.json()
    items = data.get("data", data) if isinstance(data, dict) else data
    return [{"id": a.get("id"), "platform": a.get("platform"), "username": a.get("username") or a.get("name")}
            for a in items]


def post_video(cfg, path, caption):
    pf = cfg.get("postforme", {})
    ids = pf.get("social_account_ids") or []
    if not ids:
        raise RuntimeError("no social account chosen (Settings)")
    h = _headers(cfg)
    r = requests.post(f"{API}/media/create-upload-url", headers=h, timeout=30)
    r.raise_for_status()
    up = r.json()
    with open(path, "rb") as f:
        requests.put(up["upload_url"], data=f, headers={"Content-Type": "video/mp4"}, timeout=600).raise_for_status()
    r = requests.post(f"{API}/social-posts", headers=h, timeout=60,
                      json={"caption": caption, "social_accounts": ids, "media": [{"url": up["media_url"]}]})
    r.raise_for_status()
    return r.json()
