"""Live check that the installed reader names the two Sonar findings of 26 December and passes their repairs."""

from scripts import sonar_findings

SLOW = '''import re

EXIT_ECHO = re.compile(r""" *; *echo +(["']?)[\\w =:.-]*\\$\\?\\1 *\\Z""")
text = EXIT_ECHO.sub("", text)
'''
REPAIRED = '''import re

EXIT_ECHO = re.compile(r"""; *echo (?: *(["'])[\\w =:.-]*\\$\\?\\1|[\\w =:.-]*\\$\\?) *\\Z""")
text = EXIT_ECHO.sub("", text)
'''
BLOCKING = """import tempfile


async def copy() -> None:
    with tempfile.TemporaryFile() as file:
        file.write(b"")
"""
OFF_THE_LOOP = BLOCKING.replace("tempfile.TemporaryFile()", "await asyncio.to_thread(tempfile.TemporaryFile)")
EXPECTED = {
    SLOW: [(3, sonar_findings.SLOW)],
    REPAIRED: [],
    BLOCKING: [(5, sonar_findings.BLOCKING)],
    OFF_THE_LOOP: [],
}


def named() -> bool:
    return {source: [found[:2] for found in sonar_findings.findings(source)] for source in EXPECTED} == EXPECTED
