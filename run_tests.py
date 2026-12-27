#!/usr/bin/env python3
"""通し試験。使い捨ての複製を作り、その中で席の発行・手元サーバーの起動・e2e.py を行う。
自分の agents.json / tokens.local.json と、公開済みの Worker には触らない。事前に npm install が必要。"""
import os, shutil, signal, socket, subprocess, sys, tempfile, time, urllib.request
HERE = os.path.dirname(os.path.abspath(__file__))
SEATS = [("lead", "commander"), ("worker-a", "worker"), ("test-agent", "worker"), ("owner", "operator")]
FILES = ["src", "wrangler.jsonc", "package.json", "tokens.py", "room.py", "e2e.py"]


def main():
    if not os.path.isdir(os.path.join(HERE, "node_modules", "wrangler")):
        sys.exit("先に npm install を実行してください")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    with tempfile.TemporaryDirectory(prefix="agent-room-test-") as tmp:
        for f in FILES:
            src = os.path.join(HERE, f)
            (shutil.copytree if os.path.isdir(src) else shutil.copy)(src, os.path.join(tmp, f))
        os.symlink(os.path.join(HERE, "node_modules"), os.path.join(tmp, "node_modules"))
        for name, role in SEATS:
            subprocess.run([sys.executable, "tokens.py", "issue", name, role], cwd=tmp, check=True, stdout=subprocess.DEVNULL)
        env = {**os.environ, "WRANGLER_SEND_METRICS": "false", "ROOM_URL": url}
        env.pop("ROOM_TOKEN", None)
        with open(os.path.join(tmp, "server.log"), "w+") as log:
            server = subprocess.Popen(["node", "node_modules/wrangler/bin/wrangler.js", "dev", "--ip", "127.0.0.1", "--port", str(port), "--inspector-port", "0"],
                                      cwd=tmp, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
            try:
                for _ in range(60):
                    try:
                        urllib.request.urlopen(url + "/health", timeout=2).close()
                        break
                    except OSError:
                        if server.poll() is not None:
                            break
                        time.sleep(1)
                else:
                    server.poll()
                if server.poll() is not None:
                    log.seek(0)
                    sys.exit("手元サーバーが起動しませんでした\n" + log.read()[-3000:])
                # 再発行のあとは、手元サーバーが新しい名簿を読み直すまで待つ
                reload = f'"{sys.executable}" room.py verify'
                return subprocess.run([sys.executable, "e2e.py", url, os.path.join(HERE, "TESTLOG.md"), reload], cwd=tmp, env=env).returncode
            finally:
                os.killpg(server.pid, signal.SIGTERM)
                server.wait(timeout=20)


sys.exit(main())
