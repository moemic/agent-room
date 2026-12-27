#!/usr/bin/env python3
"""curl による通し試験。ふだんは run_tests.py から呼ぶ（使い捨ての複製の中で動く）。
直接の使い方：e2e.py BASE_URL LOG_PATH "失効後に反映するコマンド"
席 lead（commander）・worker-a（worker）・test-agent（worker）・owner（operator）が必要。
トークン実値は curl の標準入力で渡し、ログには名前だけを書く。
最後に test-agent を再発行し、直前まで有効だった旧トークンが拒否されることを確かめる。"""
import datetime, json, os, subprocess, sys, tempfile, urllib.parse
HERE = os.path.dirname(os.path.abspath(__file__))
BASE, LOG, RELOAD = sys.argv[1].rstrip("/"), sys.argv[2], sys.argv[3]
load = lambda: json.load(open(os.path.join(HERE, "tokens.local.json")))
tokens = load()
secrets_seen = set(tokens.values())
lines, failures = [], []


def curl(who, method, path, body=None):
    args = ["curl", "-sS", "--max-time", "30", "-X", method, "-w", "\n%{http_code}", "-K", "-", BASE + path]
    conf = f'header = "Authorization: Bearer {tokens[who]}"\n' if who else ""
    if body is not None:
        args[1:1] = ["-H", "Content-Type: application/json", "--data-binary", json.dumps(body, ensure_ascii=False)]
    p = subprocess.run(args, input=conf, capture_output=True, text=True)
    if p.returncode:
        return 0, {"curl_error": p.stderr.strip()}
    raw, code = p.stdout.rsplit("\n", 1)
    try:
        return int(code), json.loads(raw)
    except ValueError:
        return int(code), {"raw": raw[:120]}


def check(label, who, method, path, want, body=None, test=None):
    code, data = curl(who, method, path, body)
    good = code == want and (test is None or bool(test(data)))
    if not good:
        failures.append(label)
    shown = json.dumps(data, ensure_ascii=False)
    lines.append(f"### {'PASS' if good else 'FAIL'} {label}\n```\n$ curl -X {method} {BASE}{path}"
                 + (f" -H 'Authorization: Bearer <{who}>'" if who else "")
                 + (f" -d '{json.dumps(body, ensure_ascii=False)}'" if body is not None else "")
                 + f"\nHTTP {code}（期待 {want}）\n{shown[:700]}{'…（以下略）' if len(shown) > 700 else ''}\n```\n")
    print("PASS" if good else "FAIL", label, code)
    return data


def transfer(label, who, path, want, send=None, ctype=None, test=None):
    """ファイルの中身の送受信。send があればアップロード（応答は JSON）、なければダウンロード（応答は中身と見出し）。"""
    with tempfile.TemporaryDirectory(dir=HERE, prefix=".e2e-tmp-") as d:
        src, out, head = (os.path.join(d, n) for n in ("src", "out", "head"))
        args = ["curl", "-sS", "--max-time", "60", "-o", out, "-D", head, "-w", "%{http_code}", "-K", "-", BASE + path]
        if send is not None:
            open(src, "wb").write(send)
            args[1:1] = ["-H", "Expect:", "--data-binary", "@" + src] + (["-H", f"Content-Type: {ctype}"] if ctype else [])
        p = subprocess.run(args, input=f'header = "Authorization: Bearer {tokens[who]}"\n' if who else "", capture_output=True, text=True)
        read = lambda f: open(f, "rb").read() if os.path.exists(f) else b""
        body, headers = read(out), read(head).decode("latin-1").lower()
    code = int(p.stdout or 0)
    data = json.loads(body) if send is not None and body else (body, headers)
    good = code == want and (test is None or bool(test(data)))
    if not good:
        failures.append(label)
    shown = json.dumps(data, ensure_ascii=False)[:700] if send is not None else f"（{len(body)} バイト）"
    lines.append(f"### {'PASS' if good else 'FAIL'} {label}\n```\n$ curl {BASE}{path}" + (f" -H 'Authorization: Bearer <{who}>'" if who else "")
                 + (f" --data-binary @（{len(send)} バイト）" if send is not None else "") + f"\nHTTP {code}（期待 {want}）{p.stderr.strip()}\n{shown}\n```\n")
    print("PASS" if good else "FAIL", label, code)
    return data


def section(t):
    lines.append(f"\n## {t}\n")


W, M, T = "worker-a", "lead", "test-agent"
due = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=1)).isoformat(timespec="seconds")
state = lambda s: lambda d: d["task"]["state"] == s
new = lambda **k: {"title": "通信試験の仕事", "assignee": W, "completion_conditions": "一連の状態遷移が確認できること", "next_report_deadline": due, **k}

section("条件1：到達確認")
check("GET /health は認証なしで 200", None, "GET", "/health", 200, test=lambda d: d["ok"])
check("GET / は画面を返す", None, "GET", "/", 200)
for who in (M, W, T):
    check(f"{who} の登録情報", who, "GET", "/api/me", 200, test=lambda d: d["name"] == who and d["can_accept"] == (who == M))

section("条件2：仕事の作成と inbox")
tid = check("lead が仕事を作成", M, "POST", "/api/tasks", 201, new(), state("issued"))["task"]["id"]
has = lambda kind: lambda d: any(m["task_id"] == tid and m["kind"] == kind for m in d["messages"])
check("worker-a の inbox に見える", W, "GET", "/api/inbox", 200, test=has("request"))
check("もう一度取得しても消えない", W, "GET", "/api/inbox", 200, test=has("request"))
check("担当でない test-agent の inbox には出ない", T, "GET", "/api/inbox", 200, test=lambda d: not has("request")(d))

section("条件3：受領→進捗→待ち→再開→報告")
ref = {"task_id": tid}
check("受領前の進捗報告は 409", W, "POST", "/api/progress", 409, {**ref, "body": "早すぎる報告"})
check("担当でない者の受領は 403", T, "POST", "/api/ack", 403, ref)
check("受領", W, "POST", "/api/ack", 200, ref, state("acked"))
check("受領の再送は二重記録しない", W, "POST", "/api/ack", 200, ref, lambda d: d["already"])
check("受領すると inbox から消える", W, "GET", "/api/inbox", 200, test=lambda d: not has("request")(d))
check("進捗（証拠つき）", W, "POST", "/api/progress", 201, {**ref, "body": "半分できました", "evidence": "試験ログ1"},
      lambda d: d["task"]["state"] == "working" and d["task"]["last_evidence_at"])
check("待ち先なしの待ちは 400", W, "POST", "/api/tasks/state", 400, {**ref, "state": "waiting"})
check("待ち（待ち先と期限つき）", W, "POST", "/api/tasks/state", 200, {**ref, "state": "waiting", "waiting_for": "lead の回答", "waiting_until": due}, state("waiting"))
check("再開", W, "POST", "/api/progress", 201, {**ref, "body": "再開しました"}, lambda d: d["task"]["state"] == "working" and d["task"]["waiting_for"] is None)
check("報告前の完了は 409", M, "POST", "/api/tasks/state", 409, {**ref, "state": "done"})
check("担当でない者の最終報告は 403", T, "POST", "/api/messages", 403, {**ref, "kind": "result", "body": "なりすまし"})
rid = check("最終報告（kind=result）", W, "POST", "/api/messages", 201, {**ref, "kind": "result", "body": "全部終わりました"}, state("reported"))["id"]
check("仕事一覧に反映される", M, "GET", "/api/tasks", 200,
      test=lambda d: next(t for t in d["tasks"] if t["id"] == tid)["last_report"] == "全部終わりました")
check("報告が lead の inbox に届く", M, "GET", "/api/inbox", 200, test=has("result"))

section("条件4：権限")
for who in (W, T):
    check(f"{who} は完了にできない", who, "POST", "/api/tasks/state", 403, {**ref, "state": "done"})
    check(f"{who} は仕事を作れない", who, "POST", "/api/tasks", 403, new())
check("状態は報告済みのまま", M, "GET", "/api/tasks", 200, test=lambda d: next(t for t in d["tasks"] if t["id"] == tid)["state"] == "reported")
check("lead は完了にできる", M, "POST", "/api/tasks/state", 200, {**ref, "state": "done"}, state("done"))

section("発言・差分取得・発注準備")
cid = check("全体向けの発言。偽の送信者名は無視される", T, "POST", "/api/messages", 201, {"kind": "chat", "body": "こんにちは <b>試験</b>", "sender": M})["id"]
check("差分取得と送信者の確定", W, "GET", f"/api/messages?after={cid - 1}", 200, test=lambda d: d["messages"][0]["id"] == cid and d["messages"][0]["sender"] == T)
check("全体向けの発言を処理済みにする", W, "POST", "/api/ack", 200, {"message_id": cid})
check("処理済みは自分の inbox からだけ消える（worker-a）", W, "GET", "/api/inbox", 200, test=lambda d: all(m["id"] != cid for m in d["messages"]))
check("処理済みは自分の inbox からだけ消える（lead）", M, "GET", "/api/inbox", 200, test=lambda d: any(m["id"] == cid for m in d["messages"]))
section("返信（reply_to）")
check("返信でない発言の data は null のまま", W, "GET", f"/api/messages?after={cid - 1}", 200, test=lambda d: d["messages"][0]["data"] is None)
rep = check("返信つきの発言", W, "POST", "/api/messages", 201, {"kind": "answer", "body": "返信の試験", "reply_to": cid})["id"]
check("取得すると data.reply_to が返る。宛先は全体のまま", T, "GET", f"/api/messages?after={rep - 1}", 200,
      test=lambda d: d["messages"][0]["data"] == {"reply_to": cid} and d["messages"][0]["recipient"] == "*")
check("inbox でも data.reply_to が返る", T, "GET", "/api/inbox", 200, test=lambda d: any(m["id"] == rep and m["data"] == {"reply_to": cid} for m in d["messages"]))
check("reply_to が null なら返信なしと同じ", W, "POST", "/api/messages", 201, {"kind": "chat", "body": "返信なしの試験", "reply_to": None})
for v, label in ((999999999, "存在しない ID"), (0, "0"), (-1, "負の数"), (1.5, "小数"), (str(cid), "文字列"), (True, "真偽値"), ([cid], "配列")):
    check(f"reply_to が{label}なら 400", W, "POST", "/api/messages", 400, {"kind": "chat", "body": "記録されないはずの返信", "reply_to": v})
check("400 の発言は記録されない", W, "GET", f"/api/messages?after={rep}", 200, test=lambda d: [m["body"] for m in d["messages"]] == ["返信なしの試験"])

section("個人宛て（recipient）")
pid = check("test-agent から worker-a へ個人宛て", T, "POST", "/api/messages", 201, {"kind": "chat", "body": "個人宛ての試験", "recipient": W})["id"]
got = lambda i, to: lambda d: any(m["id"] == i and m["recipient"] == to for m in d["messages"])
check("宛先つきで保存され、履歴は他の参加者にも見える", M, "GET", f"/api/messages?after={pid - 1}", 200, test=got(pid, W))
check("宛先本人の inbox に届く", W, "GET", "/api/inbox", 200, test=got(pid, W))
for who in (M, "owner", T):
    check(f"宛先でない {who} の inbox には出ない", who, "GET", "/api/inbox", 200, test=lambda d: not d["has_more"] and not got(pid, W)(d))
check("宛先でない者は処理済みにできない", M, "POST", "/api/ack", 404, {"message_id": pid})
check("宛先本人は処理済みにできる", W, "POST", "/api/ack", 200, {"message_id": pid})
check("処理済みにすると inbox から消える", W, "GET", "/api/inbox", 200, test=lambda d: not got(pid, W)(d))
drp = check("個人宛ての返信", W, "POST", "/api/messages", 201, {"kind": "answer", "body": "個人宛ての返信", "recipient": T, "reply_to": pid})["id"]
check("個人宛ての返信は宛先と reply_to が両方残る", T, "GET", "/api/inbox", 200,
      test=lambda d: any(m["id"] == drp and m["recipient"] == T and m["data"] == {"reply_to": pid} for m in d["messages"]))
last = drp
for v, label in (("*", '"*"'), (None, "null")):
    last = check(f"recipient が {label} なら全体宛て", T, "POST", "/api/messages", 201, {"kind": "chat", "body": "全体宛ての試験", "recipient": v})["id"]
    check(f"recipient が {label} の発言は全体として届く", W, "GET", "/api/inbox", 200, test=got(last, "*"))
for v, label in (("no-such-agent", "存在しない名前"), ("Lead", "大文字違いの名前"), ("", "空文字"), (1, "数値"), ([W], "配列")):
    check(f"recipient が{label}なら 400", T, "POST", "/api/messages", 400, {"kind": "chat", "body": "記録されないはずの個人宛て", "recipient": v})
check("宛先が誤りの発言は記録されない", W, "GET", f"/api/messages?after={last}", 200, test=lambda d: d["messages"] == [])
auto = check("仕事つきの発言に recipient を書いても", W, "POST", "/api/messages", 201, {**ref, "kind": "chat", "body": "仕事つきの宛先の試験", "recipient": T})["id"]
check("自動の宛先（発注者）が優先される", M, "GET", f"/api/messages?after={auto - 1}", 200, test=got(auto, M))

section("判断（decision）")
O = "owner"
opts = ["はい", "いいえ"]
dec = lambda options, **k: {"kind": "decision", "body": "判断の試験", "recipient": O, "data": {"options": options}, **k}
one = lambda i, f: lambda d: d["messages"][0]["id"] == i and f(d["messages"][0])
opened = {"options": opts, "status": "open"}
qid = check("判断を投稿（余分な項目つき）", W, "POST", "/api/messages", 201,
            dec(opts, data={"options": opts, "status": "answered", "answer": "はい", "extra": 1}))["id"]
check("決まった形だけが保存される", T, "GET", f"/api/messages?after={qid - 1}", 200, test=one(qid, lambda m: m["kind"] == "decision" and m["recipient"] == O and m["data"] == opened))
check("運用者の inbox に届く", O, "GET", "/api/inbox", 200, test=got(qid, O))
edge = [str(i) * 80 for i in range(6)]
eid = check("6個・各80字は受け付ける", W, "POST", "/api/messages", 201, dec(edge, reply_to=qid))["id"]
check("判断にも返信先をつけられる", W, "GET", f"/api/messages?after={eid - 1}", 200, test=one(eid, lambda m: m["data"] == {"options": edge, "status": "open", "reply_to": qid}))
for v, label in ((None, "null"), ("はい", "文字列"), ([], "空"), (["はい"], "1個"), (list("1234567"), "7個"), (["はい", "あ" * 81], "81字"),
                 (["はい", " "], "空白だけ"), (["はい", 1], "数値入り"), (["はい", "はい"], "重複")):
    check(f"選択肢が{label}なら 400", W, "POST", "/api/messages", 400, dec(v))
for v, label in ((None, "null"), ("x", "文字列"), ({}, "空")):
    check(f"data が{label}なら 400", W, "POST", "/api/messages", 400, dec(opts, data=v))
check("誤りの判断は記録されない", W, "GET", f"/api/messages?after={eid}", 200, test=lambda d: d["messages"] == [])
ans = lambda i, c: {"message_id": i, "choice": c}
for who in (M, W, T):
    check(f"運用者でない {who} が答えると 403", who, "POST", "/api/decisions/answer", 403, ans(qid, "はい"))
check("認証なしの回答は 401", None, "POST", "/api/decisions/answer", 401, ans(qid, "はい"))
for i, c, label in ((qid, "たぶん", "選択肢にない値"), (qid, None, "choice なし"), (cid, "はい", "判断でない発言"), (999999999, "はい", "存在しない ID"), (str(qid), "はい", "文字列の ID")):
    check(f"{label}への回答は 400", O, "POST", "/api/decisions/answer", 400, ans(i, c))
check("断られた回答では未回答のまま", W, "GET", f"/api/messages?after={qid - 1}", 200, test=one(qid, lambda m: m["data"] == opened))
answered = lambda m: {k: v for k, v in m["data"].items() if k != "answered_at"} == {"options": opts, "status": "answered", "answer": "いいえ"} and m["data"]["answered_at"]
aid = check("運用者が答える", O, "POST", "/api/decisions/answer", 201, ans(qid, "いいえ"), lambda d: answered(d["decision"]))["id"]
check("回答済みとして取得できる", T, "GET", f"/api/messages?after={qid - 1}", 200, test=one(qid, answered))
check("質問者宛ての answer 発言ができる", W, "GET", "/api/inbox", 200, test=lambda d: any(
    m["id"] == aid and m["kind"] == "answer" and m["sender"] == O and m["recipient"] == W and m["data"] == {"reply_to": qid}
    and "いいえ" in m["body"] and f"#{qid}" in m["body"] for m in d["messages"]))
check("答えた判断は運用者の inbox から消える", O, "GET", "/api/inbox", 200, test=lambda d: not got(qid, O)(d))
for c in opts:
    check(f"二重回答（{c}）は 400", O, "POST", "/api/decisions/answer", 400, ans(qid, c))
check("二重回答では発言が増えず、最初の回答が残る", W, "GET", f"/api/messages?after={qid - 1}", 200, test=lambda d: answered(d["messages"][0]) and d["messages"][-1]["id"] == aid)

section("スレッド（テーマ）")
before = check("スレッドを使う前の発言", M, "GET", "/api/messages?limit=200", 200, test=lambda d: d["messages"] and all(m["thread_id"] is None for m in d["messages"] if cid <= m["id"] <= aid))["messages"]
th = lambda i, f=lambda t: True: lambda d: any(t["id"] == i and f(t) for t in d["threads"])
t1 = check("作業者の席でもスレッドを作れる", W, "POST", "/api/threads", 201, {"name": "【試験】テーマ分け"},
           lambda d: d["thread"]["name"] == "【試験】テーマ分け" and d["thread"]["creator"] == W and d["thread"]["message_count"] == 0 and d["thread"]["last_message_at"] is None)["thread"]["id"]
t2 = check("同じ名前でも別のスレッドになる", O, "POST", "/api/threads", 201, {"name": "【試験】テーマ分け"}, lambda d: d["thread"]["id"] != t1)["thread"]["id"]
for v, label in ((None, "null"), ("", "空文字"), ("  ", "空白だけ"), (1, "数値"), ("あ" * 61, "61字")):
    check(f"名前が{label}なら 400", W, "POST", "/api/threads", 400, {"name": v})
check("名前なしは 400", W, "POST", "/api/threads", 400, {})
check("認証なしの一覧は 401", None, "GET", "/api/threads", 401)
check("認証なしの作成は 401", None, "POST", "/api/threads", 401, {"name": "x"})
inth = lambda i, **k: {"kind": "chat", "body": "テーマの試験", "thread_id": i, **k}
a1 = check("1つめのスレッドへ投稿", W, "POST", "/api/messages", 201, inth(t1))["id"]
b1 = check("2つめのスレッドへ投稿", T, "POST", "/api/messages", 201, inth(t2, recipient=W, reply_to=a1))["id"]
n1 = check("スレッドなしの投稿（thread_id が null）", M, "POST", "/api/messages", 201, inth(None))["id"]
a2 = check("仕事つきの発言もスレッドに入れられる", W, "POST", "/api/messages", 201, inth(t1, **ref))["id"]
q2 = check("判断もスレッドに入れられる", W, "POST", "/api/messages", 201, dec(opts, thread_id=t1))["id"]
r3 = check("判断への回答は同じスレッドに入る", O, "POST", "/api/decisions/answer", 201, ans(q2, "はい"), lambda d: d["decision"]["thread_id"] == t1)["id"]
ids = lambda want: lambda d: [m["id"] for m in d["messages"]] == want
check("1つめだけを取得", M, "GET", f"/api/messages?thread_id={t1}", 200, test=ids([a1, a2, q2, r3]))
check("2つめだけを取得。宛先と返信先も残る", M, "GET", f"/api/messages?thread_id={t2}", 200, test=lambda d: ids([b1])(d) and d["messages"][0]["recipient"] == W and d["messages"][0]["data"] == {"reply_to": a1})
check("スレッドなしだけを取得", M, "GET", f"/api/messages?thread_id=none&after={a1 - 1}", 200, test=ids([n1]))
check("指定なしなら全部を取得", M, "GET", f"/api/messages?after={a1 - 1}", 200, test=ids([a1, b1, n1, a2, q2, r3]))
check("絞り込みでも limit と続きの取得が使える（1回目）", M, "GET", f"/api/messages?thread_id={t1}&limit=2", 200, test=lambda d: ids([a1, a2])(d) and d["has_more"] and d["next_after"] == a2)
check("絞り込みでも limit と続きの取得が使える（2回目）", M, "GET", f"/api/messages?thread_id={t1}&limit=2&after={a2}", 200, test=lambda d: ids([q2, r3])(d) and not d["has_more"])
check("発言の data にスレッドの情報を混ぜない", M, "GET", f"/api/messages?after={a1 - 1}&limit=1", 200, test=lambda d: d["messages"][0]["data"] is None and d["messages"][0]["thread_id"] == t1)
check("inbox にもこれまでどおり届く", M, "GET", "/api/inbox", 200, test=lambda d: any(m["id"] == a1 and m["thread_id"] == t1 for m in d["messages"]))
lastat = check("最後の発言の時刻", M, "GET", f"/api/messages?after={r3 - 1}", 200)["messages"][0]["at"]
check("一覧の発言数と最終発言時刻", T, "GET", "/api/threads", 200, test=lambda d: th(t1, lambda t: t["message_count"] == 4 and t["last_message_at"] == lastat)(d) and th(t2, lambda t: t["message_count"] == 1)(d))
for v, label in ((999999999, "存在しない ID"), (0, "0"), (-1, "負の数"), (1.5, "小数"), (str(t1), "文字列"), (True, "真偽値"), ([t1], "配列")):
    check(f"投稿の thread_id が{label}なら 400", W, "POST", "/api/messages", 400, inth(v))
for v, label in (("999999999", "存在しない ID"), ("abc", "文字"), ("", "空")):
    check(f"取得の thread_id が{label}なら 400", W, "GET", f"/api/messages?thread_id={v}", 400)
check("400 の投稿は記録されない", W, "GET", f"/api/messages?after={r3}", 200, test=ids([]))
check("以前の発言は中身が変わらない", M, "GET", "/api/messages?limit=200", 200, test=lambda d: d["messages"][:len(before)] == before)

section("添付ファイル")
hist = check("添付を使う前の発言", M, "GET", f"/api/messages?limit=200&after={cid - 1}", 200, test=lambda d: d["messages"] and all("attachments" not in m for m in d["messages"]))["messages"]
MB = 1024 * 1024
PNG = bytes.fromhex("89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d49444154789c6360f8cf50000003010180b5b1d2e60000000049454e44ae426082")
up = lambda name: "/api/files?name=" + urllib.parse.quote(name)
def put(label, name, data, who=W, want=201, ctype=None, **k):
    return transfer(label, who, up(name), want, data, ctype, **k).get("file")
img = put("画像をアップロード。種類は中身で決まる", "図 1.png", PNG, ctype="text/html", test=lambda d: d["file"]["type"] == "image/png" and d["file"]["name"] == "図 1.png" and d["file"]["size"] == len(PNG))
pdf_bytes = b"%PDF-1.4\n" + bytes(range(256)) * 10
pdf = put("PDF をアップロード", "報告 'A'(1).pdf", pdf_bytes, ctype="application/pdf", test=lambda d: d["file"]["type"] == "application/pdf")
fake = put("中身が画像でなければ画像として扱わない", "偽.png", b"<script>1</script>", ctype="image/png", test=lambda d: d["file"]["type"] == "application/octet-stream")
transfer("投稿前のファイルは本人なら読める", W, f"/api/files?id={img['id']}", 200, test=lambda r: r[0] == PNG)
transfer("投稿前のファイルはほかの人には 404", M, f"/api/files?id={img['id']}", 404)
att = lambda ids, **k: {"kind": "chat", "body": "添付の試験", "attachments": ids, **k}
check("ほかの人のファイルは添付できない（400）", M, "POST", "/api/messages", 400, att([img["id"]]))
f1 = check("画像と PDF を添えて投稿（指定した順）", W, "POST", "/api/messages", 201, att([pdf["id"], img["id"]], recipient=M, reply_to=cid, thread_id=t1))["id"]
check("取得すると添付の id・名前・種類・大きさが返る。ほかの項目はそのまま", T, "GET", f"/api/messages?after={f1 - 1}", 200, test=one(f1, lambda m:
      m["attachments"] == [pdf, img] and m["body"] == "添付の試験" and m["recipient"] == M and m["thread_id"] == t1 and m["data"] == {"reply_to": cid}))
check("inbox でも添付が返る", M, "GET", "/api/inbox", 200, test=lambda d: any(m["id"] == f1 and m["attachments"] == [pdf, img] for m in d["messages"]))
transfer("ほかの参加者が PDF をダウンロード（中身と見出し）", T, f"/api/files?id={pdf['id']}", 200, test=lambda r: r[0] == pdf_bytes
         and "content-type: application/pdf" in r[1] and "attachment; filename*=utf-8''" + urllib.parse.quote(pdf["name"]).lower() in r[1] and "nosniff" in r[1])
transfer("ほかの参加者が画像をダウンロード", M, f"/api/files?id={img['id']}", 200, test=lambda r: r[0] == PNG and "content-type: image/png" in r[1])
transfer("認証なしのダウンロードは 401", None, f"/api/files?id={img['id']}", 401)
transfer("認証なしのアップロードは 401", None, up("x.txt"), 401, b"x")
transfer("存在しない ID は 404", W, "/api/files?id=999999999", 404)
transfer("ID が整数でなければ 400", W, "/api/files?id=abc", 400)
check("同じファイルは二度使えない（400）", W, "POST", "/api/messages", 400, att([img["id"]]))
big = os.urandom(5 * MB)
b1f = put("ちょうど 5MB は受け付ける", "大1.bin", big)
transfer("5MB のファイルが同じ中身で戻る", W, f"/api/files?id={b1f['id']}", 200, test=lambda r: r[0] == big)
put("5MB を1バイト超えると 400", "超過.bin", big + b"x", want=400)
put("12MB でも 400", "超過2.bin", big + big + b"x" * 2 * MB, want=400)
b2f = put("2つめの 5MB", "大2.bin", big)
tiny = put("1バイトのファイル", "小.txt", b"x", ctype="text/plain", test=lambda d: d["file"]["id"] == b2f["id"] + 1)
check("合計 10MB を1バイト超える投稿は 400", W, "POST", "/api/messages", 400, att([b1f["id"], b2f["id"], tiny["id"]]))
for v, label in (("1", "文字列"), ([str(tiny["id"])], "文字列の ID"), ([True], "真偽値"), ([999999999], "存在しない ID"), ([tiny["id"]] * 2, "重複"), (list(range(1, 12)), "11個"), ({}, "オブジェクト")):
    check(f"attachments が{label}なら 400", W, "POST", "/api/messages", 400, att(v))
check("本文が空で添付もなければ 400", W, "POST", "/api/messages", 400, {"kind": "chat", "body": " ", "attachments": []})
check("本文が誤り（数値）なら添付があっても 400", W, "POST", "/api/messages", 400, att([tiny["id"]], body=1))
check("400 の投稿は記録されない", W, "GET", f"/api/messages?after={f1}", 200, test=ids([]))
f2 = check("断られた投稿のファイルは、そのまま使える（ちょうど 10MB）", W, "POST", "/api/messages", 201, att([b1f["id"], b2f["id"]]))["id"]
f3 = check("本文なしでも添付があれば投稿できる（仕事つき）", W, "POST", "/api/messages", 201, {**ref, "kind": "chat", "attachments": [tiny["id"], fake["id"]]})["id"]
check("本文には名前が入る", M, "GET", f"/api/messages?after={f2}", 200, test=one(f3, lambda m: m["body"] == "添付：小.txt、偽.png" and m["recipient"] == M and len(m["attachments"]) == 2))
f4 = check("attachments が null なら添付なしと同じ", W, "POST", "/api/messages", 201, att(None))["id"]
check("添付なしの発言に attachments の項目は出ない", W, "GET", f"/api/messages?after={f4 - 1}", 200, test=one(f4, lambda m: "attachments" not in m))
for v, label in (("", "空"), ("a/b.txt", "/ 入り"), ("a\nb.txt", "改行入り"), ("a\u202egnp.exe", "並び順を変える文字入り"), ("あ" * 201, "201字")):
    put(f"ファイル名が{label}なら 400", v, b"x", want=400)
transfer("ファイル名なしは 400", W, "/api/files", 400, b"x")
put("空のファイルは 400", "空.txt", b"", want=400)
check("以前の発言は中身が変わらない", M, "GET", f"/api/messages?limit=200&after={cid - 1}", 200, test=lambda d: d["messages"][:len(hist)] == hist)

section("Drive リンクの許可")
FID = "1" + os.urandom(16).hex()  # 実行のたびに新しい、実在しないファイル
L1, L2 = f"https://drive.google.com/file/d/{FID}/view?usp=sharing", f"https://docs.google.com/document/u/0/d/{FID}/edit#heading=h.1"
stat = lambda u: "/api/drive/status?url=" + urllib.parse.quote(u, safe="")
is_ = lambda s, by=None: lambda d: d["link"]["status"] == s and d["link"]["approved"] == (s == "approved") and d["link"]["by"] == by and d["link"]["file_id"] == FID
listed = lambda want: lambda d: any(l["file_id"] == FID for l in d["links"]) == want
check("記録のないリンクは未許可", W, "GET", stat(L1), 200, test=lambda d: is_("none")(d) and d["history"] == [])
for who in (M, W, T):
    check(f"運用者でない {who} の許可は 403", who, "POST", "/api/drive/grant", 403, {"url": L1})
    check(f"運用者でない {who} の取り消しは 403", who, "POST", "/api/drive/revoke", 403, {"url": L1})
check("403 では状態が変わらない", W, "GET", stat(L1), 200, test=is_("none"))
rq = check("作業者が許可を申請", W, "POST", "/api/drive/request", 201, {"url": L1, "reason": "資料の確認", "thread_id": t1}, is_("requested", W))["id"]
check("申請は運用者宛ての質問として残る", O, "GET", "/api/inbox", 200, test=lambda d: any(m["id"] == rq and m["kind"] == "question" and m["recipient"] == O and m["thread_id"] == t1 and L1 in m["body"] and "資料の確認" in m["body"] for m in d["messages"]))
check("申請の重複は記録しない", T, "POST", "/api/drive/request", 200, {"url": L2}, lambda d: d["already"] and is_("requested", W)(d))
check("申請中は許可済みの一覧に出ない", W, "GET", "/api/drive/links", 200, test=listed(False))
check("status=all なら申請中も出る", W, "GET", "/api/drive/links?status=all", 200, test=listed(True))
check("運用者が許可（書き方の違う URL でも同じファイル）", O, "POST", "/api/drive/grant", 200, {"url": L2}, is_("approved", O))
check("元の URL でも許可済み", T, "GET", stat(L1), 200, test=is_("approved", O))
check("許可済みの一覧に出る", W, "GET", "/api/drive/links", 200, test=listed(True))
check("申請者に回答が届く", W, "GET", "/api/inbox", 200, test=lambda d: any(m["kind"] == "answer" and m["sender"] == O and m["recipient"] == W and m["thread_id"] == t1 and m["data"] == {"reply_to": rq} and "許可しました" in m["body"] for m in d["messages"]))
check("答えた申請は運用者の inbox から消える", O, "GET", "/api/inbox", 200, test=lambda d: not got(rq, O)(d))
check("二重の許可は記録しない", O, "POST", "/api/drive/grant", 200, {"url": L1}, lambda d: d["already"])
check("作業者は許可済みのものも取り消せない", W, "POST", "/api/drive/revoke", 403, {"url": L1})
check("運用者が取り消し", O, "POST", "/api/drive/revoke", 200, {"url": L1}, is_("revoked", O))
check("取り消すと一覧から消える", W, "GET", "/api/drive/links", 200, test=listed(False))
check("二重の取り消しは記録しない", O, "POST", "/api/drive/revoke", 200, {"url": L1}, lambda d: d["already"])
rq2 = check("取り消し後に再申請できる", T, "POST", "/api/drive/request", 201, {"url": L2}, is_("requested", T))["id"]
check("申請中の取り消しは却下になる", O, "POST", "/api/drive/revoke", 200, {"url": L2}, is_("revoked", O))
check("却下も申請者に届く", T, "GET", "/api/inbox", 200, test=lambda d: any(m["data"] == {"reply_to": rq2} and "許可しませんでした" in m["body"] for m in d["messages"]))
check("誰が・いつ・どのリンクかが台帳に残る", M, "GET", stat(L1), 200, test=lambda d: [(h["actor"], h["action"], h["url"], h["message_id"]) for h in d["history"]]
      == [(W, "request", L1, rq), (O, "grant", L2, None), (O, "revoke", L1, None), (T, "request", L2, rq2), (O, "revoke", L2, None)] and all(h["at"] for h in d["history"]))
for v, label in (("https://example.com/file/d/" + FID, "ほかのサイト"), (f"https://drive.google.com.evil.example/file/d/{FID}/view", "似せたドメイン"), (f"https://drive.google.com@evil.example/file/d/{FID}/view", "@ で偽ったもの"),
                 ("https://drive.google.com/drive/my-drive", "ファイルを指さないもの"), ("メモ", "URL でないもの"), ("", "空"), (None, "なし"), (1, "数値")):
    check(f"リンクが{label}なら 400（許可）", O, "POST", "/api/drive/grant", 400, {"url": v})
check("リンクが対象外なら 400（状態）", W, "GET", stat("https://example.com/"), 400)
check("リンクなしの状態照会は 400", W, "GET", "/api/drive/status", 400)
check("一覧の status が誤りなら 400", W, "GET", "/api/drive/links?status=x", 400)
check("以前の発言は中身が変わらない（許可のあと）", M, "GET", f"/api/messages?limit=200&after={cid - 1}", 200, test=lambda d: d["messages"][:len(hist)] == hist)

section("発注準備と入力の誤り")
check("依頼は発言として投稿できない", W, "POST", "/api/messages", 400, {"kind": "request", "body": "偽の依頼"})
check("壊れた期限は 400", M, "POST", "/api/tasks", 400, new(next_report_deadline="あした"))
check("存在しない仕事は 404", W, "POST", "/api/ack", 404, {"task_id": "T-999999"})
d2 = {"task_id": check("発注準備で作成", M, "POST", "/api/tasks", 201, new(title="発注準備の試験", assignee=T, draft=True), state("draft"))["task"]["id"]}
check("発注準備のうちは受領できない", T, "POST", "/api/ack", 409, d2)
check("発注する", M, "POST", "/api/tasks/state", 200, {**d2, "state": "issued"}, state("issued"))
check("発注後は受領できる", T, "POST", "/api/ack", 200, d2, state("acked"))
check("着手", T, "POST", "/api/progress", 201, {**d2, "body": "始めました"}, state("working"))
check("最終報告の返信先が存在しなければ 400", T, "POST", "/api/messages", 400, {**d2, "kind": "result", "body": "記録されない報告", "reply_to": 999999999})
check("400 のとき仕事の状態は変わらない", M, "GET", "/api/tasks", 200, test=lambda d: next(t for t in d["tasks"] if t["id"] == d2["task_id"])["state"] == "working")
r2 = check("最終報告にも返信先をつけられる", T, "POST", "/api/messages", 201, {**d2, "kind": "result", "body": "返信つきの最終報告", "reply_to": rep}, state("reported"))["id"]
check("最終報告の data は状態遷移と reply_to が共存する", M, "GET", f"/api/messages?after={r2 - 1}", 200,
      test=lambda d: d["messages"][0]["data"] == {"from": "working", "to": "reported", "reply_to": rep})
check("仕事つきの返信。宛先は発注者のまま", T, "POST", "/api/messages", 201, {**d2, "kind": "question", "body": "仕事つきの返信", "reply_to": r2})
check("仕事つきの返信が発注者の inbox に届く", M, "GET", "/api/inbox", 200, test=lambda d: any(m["data"] == {"reply_to": r2} and m["recipient"] == M for m in d["messages"]))
check("履歴に T の遷移がすべて残る", M, "GET", "/api/messages?limit=200&after=" + str(max(0, rid - 30)), 200, test=lambda d:
      [m["data"]["to"] for m in d["messages"] if m["task_id"] == tid and m["data"]] == ["draft", "issued", "acked", "working", "waiting", "working", "reported", "done"])

section("条件5：認証なし・失効トークン")
tokens["でたらめ"] = "ar_" + "x" * 43
for who, label in ((None, "認証なし"), ("でたらめ", "未登録のトークン")):
    for path in ("/api/me", "/api/inbox", "/api/messages", "/api/tasks", "/api/agents", "/api/threads", "/api/files?id=1", "/api/drive/links", "/api/drive/status"):
        check(f"{label}：GET {path}", who, "GET", path, 401)
    for path in ("/api/messages", "/api/ack", "/api/progress", "/api/tasks", "/api/tasks/state", "/api/files", "/api/drive/request", "/api/drive/grant", "/api/drive/revoke"):
        check(f"{label}：POST {path}", who, "POST", path, 401, {"kind": "chat", "body": "x"})
check("失効前の test-agent は使える", T, "GET", "/api/me", 200)
tokens["test-agent 旧"] = tokens[T]
for cmd in (["python3", os.path.join(HERE, "tokens.py"), "issue", T, "worker"], ["sh", "-c", RELOAD]):
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL)
tokens[T] = load()[T]
secrets_seen.add(tokens[T])
lines.append("（ここで test-agent を再発行し、旧トークンを失効させて反映した）\n")
# 反映コマンドの終了直後から、待たずに連続で確かめる（拠点ごとの遅れで旧トークンが通らないこと）
codes = [(curl(T, "GET", "/api/me")[0], curl("test-agent 旧", "GET", "/api/me")[0]) for _ in range(30)]
odd = [c for c in codes if c != (200, 401)]
if odd:
    failures.append("失効直後の連続確認")
lines.append(f"### {'FAIL' if odd else 'PASS'} 失効直後の連続確認：新トークン 200・旧トークン 401 が30回とも成立\n外れた回：{odd or 'なし'}\n")
check("再発行した test-agent は使える", T, "GET", "/api/me", 200)
check("失効した旧トークンでは読めない", "test-agent 旧", "GET", "/api/messages", 401)
check("失効した旧トークンでは書けない", "test-agent 旧", "POST", "/api/messages", 401, {"kind": "chat", "body": "失効後の投稿"})

total = sum(l.startswith("### ") for l in lines)
out = f"# 通し試験の記録\n\n- 日時：{datetime.datetime.now().astimezone().isoformat(timespec='seconds')}\n- 対象：{BASE}\n- 結果：{total - len(failures)}/{total} 合格{'　失敗：' + '、'.join(failures) if failures else ''}\n- トークンは `<名前>` に伏せてある\n" + "\n".join(lines)
if any(s in out for s in secrets_seen):
    sys.exit("中止：記録にトークン実値が含まれるため書き出さない")
open(LOG, "w").write(out)
print(f"{total - len(failures)}/{total} 合格")
sys.exit(bool(failures))
