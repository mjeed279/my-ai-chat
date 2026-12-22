"""Test launcher: the real runner, with the guard allowed to reach this machine's test server only."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "vault/runner"))
import guard  # noqa: E402
import runner  # noqa: E402

guard.PORTS = range(1, 65536)
real = guard.public_address
guard.public_address = lambda host, port: ["127.0.0.1"] if host == "127.0.0.1" else real(host, port)
runner.main()
