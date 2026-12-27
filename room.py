#!/usr/bin/env python3
"""会議室の API を呼ぶ小さな道具（Python 標準ライブラリだけで動く）。
  room.py NAME METHOD PATH [JSON]   席 NAME として API を呼ぶ。例：room.py worker-a GET /api/inbox
  room.py verify                    いまの agents.json が公開先に反映されるまで待つ（発行・失効のあとに使う）
接続先は環境変数 ROOM_URL（省略時は手元の http://127.0.0.1:8787）。
トークンは環境変数 ROOM_TOKEN、なければ同じ場所の tokens.local.json から読む。実値は表示しない。"""
import http.client, json, os, sys, time, urllib.error, urllib.request
HERE = os.path.dirname(os.path.abspath(__file__))
URL = os.environ.get("ROOM_URL", "http://127.0.0.1:8787").rstrip("/")


def read(name):
    with open(os.path.join(HERE, name), encoding="utf-8") as f:
        return json.load(f)


def token_of(name):
    token = os.environ.get("ROOM_TOKEN")
    if not token:
        try:
            token = read("tokens.local.json").get(name)
        except FileNotFoundError:
            pass
    if not token:
        sys.exit(f"{name} のトークンがありません（ROOM_TOKEN か tokens.local.json が必要）")
    return token


def call(token, method, path, body=None):
    """(HTTP の番号, 応答) を返す。通信そのものの失敗は OSError。"""
    # 既定の User-Agent は Cloudflare に拒否されることがあるため明示する
    headers = {"Authorization": "Bearer " + token, "User-Agent": "agent-room-client"}
    data = None
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(URL + path, method=method, data=data, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            code, raw = r.status, r.read()
    except urllib.error.HTTPError as e:
        code, raw = e.code, e.read()
    except http.client.HTTPException as e:  # 応答が途中で切れた（IncompleteRead など）
        raise OSError(f"応答が途中で切れました：{e!r}") from e
    try:
        return code, json.loads(raw)
    except ValueError:
        return code, {"error": "not_json", "message": raw[:120].decode("utf-8", "replace")}


def verify():
    tokens, version = read("tokens.local.json"), read("agents.json")["version"]
    if not tokens:
        sys.exit("有効なトークンが1つもないため、確認できません")
    token = next(iter(tokens.values()))
    for _ in range(60):
        try:
            code, me = call(token, "GET", "/api/me")
            if code == 200 and me.get("config_version") == version:
                return print(f"名簿 第{version}版の反映を確認しました：{URL}")
        except OSError:
            pass
        time.sleep(2)
    sys.exit(f"名簿 第{version}版の反映を確認できません（失効が効いていない可能性があります）：{URL}")


def main():
    if sys.argv[1:] == ["verify"]:
        return verify()
    if len(sys.argv) not in (4, 5):
        sys.exit(__doc__)
    name, method, path = sys.argv[1:4]
    code, data = call(token_of(name), method, path, json.loads(sys.argv[4]) if len(sys.argv) == 5 else None)
    print(json.dumps(data, ensure_ascii=False, indent=2))
    if not 200 <= code < 300:
        sys.exit(f"HTTP {code}")


if __name__ == "__main__":
    main()
