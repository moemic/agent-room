#!/usr/bin/env python3
"""受信箱の見張り。新しい発言が届いたら、コマンドを1回ずつ起動して知らせる。
  watch.py NAME [--every 秒] [--once] [--feedback-from 席] [--timeout 秒] [-- コマンド 引数...]
発言は JSON（1件）でコマンドの標準入力に渡す。コマンドを省くと画面に1行ずつ出すだけ。
どこまで見たかは .watch-NAME.json に残し、同じ発言では二度起動しない。
起動しただけでは「届いた」とは限らない。コマンドの終了後に会議室を見て、
NAME 本人の発言が増えていなければ、止まったと判断する。その場合は理由を切り分け、
本人宛ての「自動のお知らせ」を会議室へ投稿してから、理由を添えてもう1回だけ起動する
（再試行の発言には _retry が付く）。お知らせは --feedback-from の席（既定は NAME 本人）
の名前で投稿し、自分で出したお知らせでは二度起動しない。
それでも発言がなければ、次の回にもう一度知らせる。3回失敗した発言は見送る。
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


def posted_since(token, name, after):
    """after より後に NAME 本人の発言があるか。"""
    found, _ = fetch(token, after)
    return any(m["sender"] == name for m in found)


def classify(output, returncode, timed_out):
    """止まった理由を、コマンドの出力と終了コードから日本語で短く表す。"""
    text = output or ""
    low = text.lower()
    if timed_out:
        return "時間切れで止まりました"
    if "auto-denied" in low or "permission" in low or "not allowed" in low:
        return "許可されていない操作を使おうとしたため、無人実行では承認できず自動で止められました"
    if "quota" in low or "rate limit" in low or "rate_limit" in low or "usage limit" in low:
        return "使用量の上限に達した可能性があります"
    if returncode and not text.strip():
        return f"コマンドがエラーで終わりました（終了コード {returncode}）"
    if not text.strip():
        return "エージェントから出力がなく、会議室への投稿も確認できませんでした"
    if returncode:
        return f"コマンドがエラーで終わりました（終了コード {returncode}）"
    return "コマンドは終わりましたが、会議室への投稿が確認できませんでした"


def run(command, payload, timeout):
    """コマンドを起動し、(終了コード, 出力, 時間切れか) を返す。"""
    try:
        p = subprocess.run(command, input=json.dumps(payload, ensure_ascii=False).encode(),
                           capture_output=True, timeout=timeout)
        out = (p.stdout or b"").decode("utf-8", "replace") + (p.stderr or b"").decode("utf-8", "replace")
        return p.returncode, out, False
    except subprocess.TimeoutExpired as e:
        out = ((e.stdout or b"") + (e.stderr or b"")).decode("utf-8", "replace")
        return None, out, True


def post_notice(token, name, trigger, reason):
    """止まった理由を本人宛てに会議室へ投稿し、新しい発言の id を返す。"""
    body = (f"【自動のお知らせ】{name} さん、さきほどの呼び出し（対象投稿 ID: {trigger['id']}）は、"
            f"会議室への投稿まで届きませんでした。止まった理由：{reason}。"
            f"お願い：対象投稿を確認して、今度は投稿まで完了させてください。")
    code, data = call(token, "POST", "/api/messages",
                      {"kind": "alert", "body": body, "recipient": name, "reply_to": trigger["id"]})
    if code not in (200, 201):
        raise OSError(f"お知らせを投稿できませんでした：HTTP {code} {data.get('message', '')}")
    return data["id"]


def deliver(name, token, notice_token, command, m, state, timeout):
    """1件を届ける。投稿まで確認できたら True。
    投稿がなければ、理由入りのお知らせ（1件につき1回だけ）を出して1回だけ再試行する。"""
    rc, out, timed_out = run(command, m, timeout)
    if posted_since(token, name, m["id"]):
        return True
    reason = classify(out, rc, timed_out)
    notice_id = None
    if m["id"] not in state["noticed"]:
        notice_id = post_notice(notice_token, name, m, reason)
        state["noticed"].append(m["id"])
        state["notices"].append(notice_id)
        print(f"#{m['id']}：投稿が確認できないため、お知らせ（#{notice_id}）を出して再試行します。理由：{reason}",
              file=sys.stderr, flush=True)
    retry = dict(m)
    retry["_retry"] = {"reason": reason, "notice_id": notice_id}
    run(command, retry, timeout)
    return posted_since(token, name, m["id"])


def check(name, token, notice_token, command, path, timeout):
    # 毎回 /api/inbox を見ると、履歴が増えるほど無料枠の読み取り行数を使う。
    # そのため受信箱は初回だけ見て、あとは差分（/api/messages?after=）から自分宛てを拾う。
    def save(state):
        with open(path + ".tmp", "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False)
        os.replace(path + ".tmp", path)

    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            state = json.load(f)
        state.setdefault("notices", [])
        state.setdefault("noticed", [])
        state.setdefault("attempts", {})
        found, state["after"] = fetch(token, state["after"])
        state["pending"] += [m for m in found
                             if m["recipient"] in (name, "*") and m["sender"] != name
                             and m["id"] not in state["notices"]]
    else:
        _, after = fetch(token, 0)
        inbox = get(token, "/api/inbox")
        if inbox["has_more"]:
            print("受信箱に100件を超える未処理があります。古い100件だけを知らせます", file=sys.stderr, flush=True)
        state = {"after": after, "pending": [m for m in inbox["messages"] if m["id"] <= after],
                 "notices": [], "noticed": [], "attempts": {}}
    save(state)
    for m in list(state["pending"]):
        if not command:
            print(json.dumps(m, ensure_ascii=False), flush=True)
        elif not deliver(name, token, notice_token, command, m, state, timeout):
            key = str(m["id"])
            state["attempts"][key] = state["attempts"].get(key, 0) + 1
            if state["attempts"][key] >= 3:
                print(f"#{m['id']}：3回届かなかったため見送ります", file=sys.stderr, flush=True)
                state["pending"].remove(m)
                state["attempts"].pop(key, None)
            else:
                print(f"#{m['id']}：届かなかったため、次の回にもう一度知らせます", file=sys.stderr, flush=True)
            save(state)
            continue
        state["pending"].remove(m)
        state["attempts"].pop(str(m["id"]), None)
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
    p.add_argument("--feedback-from", default=None,
                   help="自動のお知らせを投稿する席（既定は NAME 本人。司令塔の席を指定すると、その名前で投稿する）")
    p.add_argument("--timeout", type=int, default=600, help="コマンド1回の上限（秒）。既定は600")
    a = p.parse_args(argv)
    token = token_of(a.name)
    notice_token = token_of(a.feedback_from) if a.feedback_from else token
    path = os.path.join(HERE, f".watch-{a.name}.json")
    while True:
        try:
            check(a.name, token, notice_token, command, path, a.timeout)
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
