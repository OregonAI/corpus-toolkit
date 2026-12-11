"""One table row as a line, shared by the Word and Excel readers (corpus-toolkit#251)."""


def join_row(cells: list[str]) -> str:
    """The cells joined by ' | '. A row whose first cell is empty starts at its pipe (`| b`), not
    after a space (` | b`), which is how an HTML table row reads too. An empty middle cell keeps
    its place (`a |  | c`)."""
    line = " | ".join(cells)
    return line[1:] if cells and not cells[0] else line
