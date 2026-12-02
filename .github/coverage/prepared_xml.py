import gc
import multiprocessing
import shutil
import signal
import socket
import sys
import tempfile
from pathlib import Path
from types import FrameType
from typing import NoReturn

from coverage import Coverage
from coverage.files import GlobMatcher, prep_patterns
from coverage.parser import PythonParser
from coverage.plugin import FileReporter
from coverage.python import PythonFileReporter
from coverage.types import TMorf
from parallel_xml import join, split


class PreparedCoverage(Coverage):
    def __init__(self, config: str, prepared: dict[str, PythonParser]) -> None:
        super().__init__(config_file=config)
        self.prepared = prepared

    def _get_file_reporter(self, morf: TMorf) -> FileReporter:
        reporter = super()._get_file_reporter(morf)
        if isinstance(reporter, PythonFileReporter):
            reporter._parser = self.prepared.get(str(Path(reporter.filename).resolve()))
        return reporter


def prepare(config: str) -> dict[str, PythonParser]:
    coverage = Coverage(config_file=config)
    coverage._init()
    include = GlobMatcher(prep_patterns(coverage.config.report_include)) if coverage.config.report_include else None
    omit = GlobMatcher(prep_patterns(coverage.config.report_omit)) if coverage.config.report_omit else None
    prepared = {}
    for source in coverage.config.source or []:
        for path in sorted(Path(source).rglob("*.py")):
            reporter = PythonFileReporter(str(path), coverage)
            if include and not include.match(reporter.filename) or omit and omit.match(reporter.filename):
                continue
            parser = reporter.parser
            parser.arcs()
            prepared[str(Path(reporter.filename).resolve())] = parser
    return prepared


def _write(config: str, prepared: dict[str, PythonParser], part: list[str], output: Path) -> None:
    coverage = PreparedCoverage(config, prepared)
    coverage.load()
    coverage.xml_report(morfs=part, outfile=str(output))


def report(config: str, workers: int, output: Path, prepared: dict[str, PythonParser]) -> int:
    coverage = Coverage(config_file=config)
    coverage.load()
    parts = split(sorted(coverage.get_data().measured_files()), workers)
    context = multiprocessing.get_context("fork")
    running = []
    with tempfile.TemporaryDirectory() as folder:
        reports = [Path(folder) / f"{index}.xml" for index in range(len(parts))]
        try:
            for part, path in zip(parts, reports):
                process = context.Process(target=_write, args=(config, prepared, part, path))
                process.start()
                running.append(process)
            for process in running:
                process.join()
            failed = [process.exitcode for process in running if process.exitcode]
            if failed:
                return failed[0] or 1
            if len(reports) == 1:
                shutil.move(reports[0], output)
            else:
                join(reports, output)
        finally:
            for process in running:
                if process.is_alive():
                    process.terminate()
                process.join()
    print(f"Wrote coverage XML from {len(parts)} prepared parts", flush=True)
    return 0


def _terminate(_signum: int, _frame: FrameType | None) -> NoReturn:
    raise SystemExit(1)


def serve(config: str, workers: int, output: Path, address: Path) -> int:
    gc.disable()
    signal.signal(signal.SIGTERM, _terminate)
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
            listener.bind(str(address))
            listener.listen(1)
            prepared = prepare(config)
            print(f"Prepared {len(prepared)} Python sources", flush=True)
            connection, _ = listener.accept()
            with connection:
                status = report(config, workers, output, prepared)
                connection.sendall(str(status).encode())
            return status
    finally:
        address.unlink(missing_ok=True)


def finish(address: Path) -> int:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(300)
        connection.connect(str(address))
        with connection.makefile("rb") as stream:
            status = stream.read()
    if not status:
        raise RuntimeError("The source parser returned no status")
    return int(status)


if __name__ == "__main__":
    if sys.argv[1] == "--finish":
        sys.exit(finish(Path(sys.argv[2])))
    sys.exit(serve(sys.argv[1], int(sys.argv[2]), Path(sys.argv[3]), Path(sys.argv[4])))
