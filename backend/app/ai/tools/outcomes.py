"""How an action ended, read from the text its tool returned."""
from langchain_core.messages import ToolMessage

STOPPED = "Stopped before it finished"
NOT_RUN = "Not run"
NOT_STARTED = f"{NOT_RUN}: the reply was stopped before this action started. Nothing was changed."
UNKNOWN = (
    "No result was recorded for this action. It may have run completely, partly or not at all. "
    "Check the current state before relying on it or repeating it."
)
STILL_RUNNING = "Part of it could not be ended and may still be running."
COMMAND_TOOL = "run_terminal_command"
BUILT_IN = (COMMAND_TOOL, "edit_workspace_file")


def action_outcome(message: ToolMessage) -> str:
    """Return completed, failed, rejected, stopped, not_run or unknown."""
    output = str(message.content)
    if output.startswith("Action rejected"):
        return "rejected"
    if message.name in BUILT_IN:
        if STILL_RUNNING in output.split("\n", 1)[0]:
            return "unknown"
        if output.startswith((STOPPED, "Error: Command timed out")):
            return "stopped"
        if output.startswith(NOT_RUN):
            return "not_run"
    elif output.startswith("Error from MCP server") and output.endswith("Request timed out"):
        return "unknown"  # The server got the request and may still carry it out.
    failed_command = (message.name == COMMAND_TOOL and output.startswith("Exit code: ")
                      and not output.startswith("Exit code: 0"))
    if failed_command or message.status == "error" or output.startswith(
            ("Error:", "Error from MCP server", "Error executing command:")):
        return "failed"
    return "completed"
