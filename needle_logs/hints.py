"""Recovery instructions shared by the log reader and its MCP entry point."""
import re


SOURCE_HINT = ("logs source requires event_id. First call events for the file or session, "
               "then call source with just the chosen event's event_id.")


def limit_hint(operation, maximum):
    how = ("Narrow the search query for fewer matches." if operation == "search" else
           "To page events, repeat operation=events with since_cursor=next_cursor from the previous result.")
    return f"logs limit must be an integer from 1 to {maximum}. Try limit={maximum}. {how}"


def provider_mismatch(actual, requested):
    return (f"The selected recording uses provider {actual!r}. You requested {requested!r}. "
            "Omit provider to use the recording's provider or select a different session.")


def journal_hint(name=None):
    # A query is literal text, not necessarily a program name. Only copy a
    # bounded single tag into the example; paths, pane IDs and prose stay out.
    tag = name if (isinstance(name, str) and
                   re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.@:-]{0,127}", name) and
                   not name.isdecimal() and not name.endswith(".") and
                   name.lower() not in ("the", "this", "that", "it")) else "NAME"
    return ("For system-journal errors, call kilix_system_read with request: "
            f'"errors from the program {tag} in the last 15 minutes". '
            "Use the intended program tag and time window; this is an example, "
            "no journal entries were read.")
