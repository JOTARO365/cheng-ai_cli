class SheetsSim:
    def __init__(self, data: dict[str, list[list[str]]] | None = None) -> None:
        self.data = data or {}
        self.appended: list[tuple[str, list[str]]] = []
        self.credentials: list[str] = []

    def values(self, sheet_id, rng, credential):
        self.credentials.append(credential)
        return [list(r) for r in self.data.get(sheet_id, [])]

    def append(self, sheet_id, row, credential):
        self.credentials.append(credential)
        self.appended.append((sheet_id, list(row)))
