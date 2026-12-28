"""Linux PTY microbenchmark, no user history or model calls."""

import os, sys, pty, time, termios, select, signal, tempfile, json
import pathlib, statistics


def run(exe, kind, stock):
    with tempfile.TemporaryDirectory() as tmp:
        home = pathlib.Path(tmp)
        (home / ".git").mkdir()
        (home / "config.toml").write_text(
            f"""
model="gpt-5.4"
model_provider="mock"
check_for_update_on_startup=false
[model_providers.mock]
name = "mock"
base_url = "http://127.0.0.1:1/v1"
wire_api = "responses"
requires_openai_auth = false
supports_websockets = false
[projects."{tmp}"]
trust_level="trusted"
"""
        )
        start = time.monotonic()
        pid, fd = pty.fork()
        if not pid:
            os.chdir(tmp)
            termios.tcsetwinsize(0, (38, 148))
            os.execve(
                exe,
                [exe, "--no-daemon"],
                dict(
                    PATH="/usr/local/bin:/usr/bin:/bin",
                    GIT_ALLOW_PROTOCOL="file",
                    TERM="xterm-256color",
                    LANG="C.UTF-8",
                    CODEX_HOME=tmp,
                    HOME=tmp,
                    CODEX_DECISIONS_CLI=stock,
                ),
            )

        def drain(secs, until=b""):
            end = time.monotonic() + secs
            out = b""
            while (
                time.monotonic() < end
                and select.select([fd], [], [], max(0, end - time.monotonic()))[0]
            ):
                out += os.read(fd, 65536)
                if until and until in out:
                    break
                if b"\x1b[6n" in out[-20:]:
                    os.write(fd, b"\x1b[1;1R")
            return out

        def processes(root):
            yield root
            proc = pathlib.Path(f"/proc/{root}/task")
            for path in proc.glob("*/children"):
                try:
                    for child in path.read_text().split():
                        yield from processes(int(child))
                except FileNotFoundError:
                    pass

        def usage():
            ticks = pss = 0
            for proc in set(processes(pid)):
                try:
                    ticks += sum(
                        map(
                            int,
                            pathlib.Path(f"/proc/{proc}/stat")
                            .read_text()
                            .split()[13:15],
                        )
                    )
                    pss += int(
                        next(
                            line.split()[1]
                            for line in pathlib.Path(f"/proc/{proc}/smaps_rollup")
                            .read_text()
                            .splitlines()
                            if line.startswith("Pss:")
                        )
                    )
                except FileNotFoundError:
                    pass
            return ticks, pss / 1024

        try:
            init = drain(6, b"gpt-5.4")
            assert b"gpt-5.4" in init, init[-500:]
            init_time = time.monotonic() - start
            drain(0.6)
            if kind == "on":
                os.write(fd, b"/decisions on\r")
                m = drain(0.6)
                assert b"Project graph" in m, m[-500:]
            before, pss = usage()
            idle = drain(1)
            ticks = usage()[0] - before
            val = []
            chunks = []
            for key in b"xyzq" * 8:
                t = time.monotonic()
                os.write(fd, bytes([key]))
                data = drain(0.35, bytes([key]))
                assert bytes([key]) in data, "missing echo"
                val.append(1000 * (time.monotonic() - t))
                chunks.append(data + drain(0.055))
            measurements = dict(
                mode=kind,
                startup_ms=round(init_time * 1000, 1),
                idle_tree_cpu_ms=ticks * 1000 / os.sysconf("SC_CLK_TCK"),
                tree_pss_MiB=round(pss, 1),
                idle_bytes=len(idle),
                p50_ms=round(statistics.median(val), 2),
                p95_ms=round(sorted(val)[int(len(val) * 0.95)], 2),
                output_bytes=sum(map(len, chunks)),
            )
            print(json.dumps(measurements), flush=True)
        finally:
            os.kill(pid, signal.SIGHUP)
            os.close(fd)
            os.waitpid(pid, 0)


if __name__ == "__main__":
    stock = str(pathlib.Path(sys.argv[1]).absolute())
    plugin = str(pathlib.Path(sys.argv[2]).absolute())
    for kind in ("stock", "dormant", "on"):
        run(stock if kind == "stock" else plugin, kind, stock)
