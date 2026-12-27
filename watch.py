#!/usr/bin/env python3
"""受信箱の見張り。新しい発言が届いたら、コマンドを1回ずつ起動して知らせる。
  watch.py NAME [--every 秒] [--once] [-- コマンド 引数...]
発言は JSON（1件）でコマンドの標準入力に渡す。コマンドを省くと画面に1行ずつ出すだけ。
どこまで見たかは .watch-NAME.json に残し、同じ発言では二度起動しない。
コマンドが失敗（終了コードが 0 以外）した発言は、次の回にもう一度知らせる。
接続先とトークンの決め方は room.py と同じ。受信箱の片づけ（/api/ack）はエージェント側の仕事。"""
import argparse, json, os, subprocess, sys, time
from room import HERE, call, token_of


def get(token, path):
    code, data = call(token, "GET", path)
    if code == 401:
        sys.exit("トークンが無効です（失効・再発行されていないか確認してください）")
    if code != 200:
        raise OSError(f"HTTP {code} {data.get('message', '')}")
    return data


def fetch(token, after):
    """after より後の発言をすべて取り、(発言, 次の after) を返す。"""
    found, more = [], True
    while more:
        page = get(token, f"/api/messages?after={after}&limit=200")
        found += page["messages"]
        after, more = page["next_after"], page["has_more"]
    return found, after


def check(name, token, command, path):
    # 毎回 /api/inbox を見ると、履歴が増えるほど無料枠の読み取り行数を使う。
    # そのため受信箱は初回だけ見て、あとは差分（/api/messages?after=）から自分宛てを拾う。
    def save(state):
        with open(path + ".tmp", "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False)
        os.replace(path + ".tmp", path)

    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            state = json.load(f)
        found, state["after"] = fetch(token, state["after"])
        state["pending"] += [m for m in found if m["recipient"] in (name, "*") and m["sender"] != name]
    else:
        _, after = fetch(token, 0)
        inbox = get(token, "/api/inbox")
        if inbox["has_more"]:
            print("受信箱に100件を超える未処理があります。古い100件だけを知らせます", file=sys.stderr, flush=True)
        state = {"after": after, "pending": [m for m in inbox["messages"] if m["id"] <= after]}
    save(state)
    for m in list(state["pending"]):
        if not command:
            print(json.dumps(m, ensure_ascii=False), flush=True)
        elif subprocess.run(command, input=json.dumps(m, ensure_ascii=False).encode()).returncode:
            print(f"#{m['id']}：コマンドが失敗したため、次の回にやり直します", file=sys.stderr, flush=True)
            continue
        state["pending"].remove(m)
        save(state)


def main():
    argv, command = sys.argv[1:], []
    if "--" in argv:
        i = argv.index("--")
        argv, command = argv[:i], argv[i + 1:]
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("name")
    p.add_argument("--every", type=int, default=60, help="確認の間隔（秒）。既定は60")
    p.add_argument("--once", action="store_true", help="1回だけ確認して終わる（cron などから使う）")
    a = p.parse_args(argv)
    token, path = token_of(a.name), os.path.join(HERE, f".watch-{a.name}.json")
    while True:
        try:
            check(a.name, token, command, path)
        except OSError as e:
            print(f"確認できませんでした：{e}", file=sys.stderr, flush=True)
            if a.once:
                sys.exit(1)
        if a.once:
            return
        time.sleep(max(5, a.every))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
