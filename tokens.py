#!/usr/bin/env python3
"""トークンの発行・失効。反映には Worker の再公開（npx wrangler deploy）が必要。
  tokens.py issue NAME ROLE   発行（同名の古いトークンは同時に失効）
  tokens.py revoke NAME       失効
実値は tokens.local.json（600）だけ、agents.json にはハッシュだけを置く。実値は表示しない。"""
import datetime, hashlib, json, os, secrets, sys
HERE = os.path.dirname(os.path.abspath(__file__))
LOCAL, AGENTS = os.path.join(HERE, "tokens.local.json"), os.path.join(HERE, "agents.json")


def load(path, default):
    return json.load(open(path)) if os.path.exists(path) else default


def save(path, data, mode):
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def main():
    if len(sys.argv) < 3 or sys.argv[1] not in ("issue", "revoke") or (sys.argv[1] == "issue") != (len(sys.argv) == 4):
        sys.exit(__doc__)
    cmd, name = sys.argv[1:3]
    local, agents = load(LOCAL, {}), load(AGENTS, {"version": 0, "agents": []})
    config, agents = agents, agents["agents"]
    agent = next((a for a in agents if a["name"] == name), None)
    if cmd == "issue":
        if sys.argv[3] not in ("commander", "operator", "worker"):
            sys.exit("ROLE は commander / operator / worker")
        if not agent:
            agent = {"name": name, "tokens": []}
            agents.append(agent)
        agent["role"] = sys.argv[3]
    elif not agent:
        sys.exit("その名前は登録されていません")
    now = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
    for t in agent["tokens"]:
        t.setdefault("revoked_at", now)
    local.pop(name, None)
    if cmd == "issue":
        token = "ar_" + secrets.token_urlsafe(32)
        local[name] = token
        agent["tokens"].append({"sha256": hashlib.sha256(token.encode()).hexdigest(), "issued_at": now})
    save(LOCAL, local, 0o600)
    config["version"] += 1
    save(AGENTS, config, 0o644)
    print(f"{cmd} {name}: ok（反映には npx wrangler deploy が必要）")


main()
