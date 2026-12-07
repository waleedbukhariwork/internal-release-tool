"""Read-only diagnostics shared by the MCP server and the dashboard API."""
import re

from . import kube

ERROR_LINE = re.compile(r"(Traceback|Error|Exception|HTTP/1\.\d\" 5\d\d|  File )")
MAX_LOG_LINES = 40


def log_error_lines(silo: str, limit: int = MAX_LOG_LINES) -> list[str]:
    """Error-looking lines from the silo's app logs (bounded). The caller must have
    validated `silo` against the inventory."""
    try:
        logs = kube.kubectl("logs", "-n", silo, "deploy/app", "--tail=300", timeout=45)
    except kube.KubeError as e:
        return [f"(could not read logs: {e})"]
    return [l for l in logs.splitlines() if ERROR_LINE.search(l)][-limit:]
