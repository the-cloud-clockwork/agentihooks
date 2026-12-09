class DepInputs:
    def relative(self, opened: set[str]) -> list[str]:
        # ruleid: feature-dep-tail-finalization
        return [path for path in opened if os.path.isfile(path)]

    def shared_relative(self) -> set[str]:
        # ruleid: feature-dep-tail-finalization
        return {path for path in self.shared if os.path.isfile(path)}


class DepInputs:
    def relative(self, opened: set[str]) -> list[str]:
        # ok: feature-dep-tail-finalization
        return [path for path in opened if self.file(path)]

    def shared_relative(self) -> set[str]:
        # ok: feature-dep-tail-finalization
        return {path for path in self.shared if self.file(path)}
