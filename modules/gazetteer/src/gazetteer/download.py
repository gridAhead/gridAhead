# SPDX-FileCopyrightText: 2026 Hendrik Huyskens <https://github.com/henhuy> © Reiner Lemoine Institut
#
# SPDX-License-Identifier: Apache-2.0

"""Download the gazetteer sources into `$NAP_DATA_DIR/gazetteer/` (ADR-0007).

- BKG GN250 (dl-de/by-2-0): places, kept as the downloaded ZIP.
- BKG VG250 (dl-de/by-2-0): municipality and district polygons, the GeoPackage unpacked.
- OpenStreetMap via Overpass (ODbL 1.0): named places, substations and plants in Germany.
- MaStR Gesamtdatenexport (dl-de/by-2-0): only the market actor files, read from the remote
  ZIP by HTTP range requests, reduced to grid operators with a BNetzA Betriebsnummer.

The BNetzA DSO areas are not downloaded; they are placed in the folder by hand.
"""

import csv
import http.client
import io
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path
from typing import IO
from xml.etree import ElementTree

USER_AGENT = "gridAhead-gazetteer"
GN250_URL = "https://daten.gdz.bkg.bund.de/produkte/sonstige/gn250/aktuell/gn250.utm32s.csv.zip"
VG250_URL = (
    "https://daten.gdz.bkg.bund.de/produkte/vg/vg250_ebenen_0101/aktuell/"
    "vg250_01-01.utm32s.gpkg.ebenen.zip"
)
STATUS_MEMBER = "dokumentation/aktualitaet.txt"
MASTR_PAGE = "https://www.marktstammdatenregister.de/MaStR/Datendownload"
MASTR_EXPORT = re.compile(
    r"https://download\.marktstammdatenregister\.de/Gesamtdatenexport_(\d{8})_[\d.]+\.zip"
)
MASTR_MEMBER = re.compile(r"Marktakteure_\d+\.xml")
OVERPASS_URL = "https://overpass-api.de/api/interpreter"
OVERPASS_QUERY = """[out:json][timeout:1800];
area["ISO3166-1"="DE"][admin_level=2]->.de;
(
  nwr[place~"^(city|town|village|suburb|quarter|hamlet|locality|isolated_dwelling)$"][name](area.de);
  nwr[power~"^(substation|plant)$"][name](area.de);
);
out center tags;
"""
OVERPASS_BUSY = {429, 502, 503, 504}
OVERPASS_ATTEMPTS = 5
TIMEOUT = 1900
FILES = {
    "gn250": "gn250.csv.zip",
    "vg250": "vg250.gpkg",
    "osm": "osm.json",
    "mastr": "mastr_dso.csv",
}


def request(
    url: str, data: bytes | None = None, headers: dict | None = None
) -> http.client.HTTPResponse:
    """Open a URL with this tool's User-Agent.

    Args:
        url: URL to open.
        data: POST body; None for GET.
        headers: Extra request headers.

    Returns:
        The open response.
    """
    return urllib.request.urlopen(
        urllib.request.Request(
            url, data=data, headers={"User-Agent": USER_AGENT, **(headers or {})}
        ),
        timeout=TIMEOUT,
    )


def write(path: Path, content: bytes) -> None:
    """Write a file so that an interrupted download leaves no half file behind.

    Args:
        path: Target file.
        content: File content.
    """
    partial = path.with_name(f"{path.name}.partial")
    partial.write_bytes(content)
    partial.replace(path)


def fetch_gn250(folder: Path) -> str:
    """Download GN250.

    Args:
        folder: The gazetteer folder.

    Returns:
        The data status of GN250.
    """
    with request(GN250_URL) as response:
        content = response.read()
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        status = archive.read(STATUS_MEMBER).decode("utf-8-sig").strip()
    write(folder / FILES["gn250"], content)
    return status


def fetch_vg250(folder: Path) -> str:
    """Download VG250 and unpack its GeoPackage.

    Args:
        folder: The gazetteer folder.

    Returns:
        The data status of VG250.
    """
    with request(VG250_URL) as response:
        content = response.read()
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        status = archive.read(STATUS_MEMBER).decode("utf-8-sig").strip()
        [member] = [name for name in archive.namelist() if name.endswith(".gpkg")]
        write(folder / FILES["vg250"], archive.read(member))
    return status


def fetch_osm(folder: Path) -> str:
    """Run the Overpass query and return the OSM data timestamp.

    Overpass is busy at times: 429 and 5xx answers are retried with a growing pause.

    Args:
        folder: The gazetteer folder.

    Returns:
        The OSM data timestamp.

    Raises:
        SystemExit: If Overpass reports incomplete data.
    """
    data = urllib.parse.urlencode({"data": OVERPASS_QUERY}).encode()
    for attempt in range(1, OVERPASS_ATTEMPTS + 1):
        try:
            with request(OVERPASS_URL, data=data) as response:
                content = response.read()
            break
        except urllib.error.HTTPError as error:
            if error.code not in OVERPASS_BUSY or attempt == OVERPASS_ATTEMPTS:
                raise
            print(f"Overpass busy ({error.code}), retrying …", file=sys.stderr)
            time.sleep(60 * attempt)
    answer = json.loads(content)
    # Overpass reports a timeout or memory error as a remark next to partial data.
    if "error" in answer.get("remark", ""):
        raise SystemExit(f"error: Overpass returned incomplete data: {answer['remark']}")
    write(folder / FILES["osm"], content)
    return answer["osm3s"]["timestamp_osm_base"]


class RemoteFile(io.RawIOBase):
    """A seekable read-only file over HTTP range requests."""

    def __init__(self, url: str) -> None:
        self.url = url
        self.position = 0
        with request(url, headers={"Range": "bytes=0-0"}) as response:
            content_range = response.headers.get("Content-Range")
        if response.status != 206 or not content_range:
            raise OSError(f"{url} does not support range requests")
        self.size = int(content_range.rpartition("/")[2])

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self.position

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        base = {io.SEEK_SET: 0, io.SEEK_CUR: self.position, io.SEEK_END: self.size}[whence]
        self.position = base + offset
        return self.position

    def readinto(self, buffer: memoryview | bytearray) -> int:
        """Read the next bytes into the buffer with one range request."""
        end = min(self.position + len(buffer), self.size) - 1
        if end < self.position:
            return 0
        with request(self.url, headers={"Range": f"bytes={self.position}-{end}"}) as response:
            if response.status != 206:
                raise OSError(f"{self.url} does not support range requests")
            data = response.read()
        buffer[: len(data)] = data
        self.position += len(data)
        return len(data)


def mastr_operators(stream: IO[bytes]) -> list[tuple[str, str, str]]:
    """Grid operators with a BNetzA Betriebsnummer from one MaStR market actor file.

    The files of one export come in UTF-8 or UTF-16; the XML parser tells them apart.

    Args:
        stream: A `Marktakteure_<n>.xml` file.

    Returns:
        (MaStR number, Betriebsnummer, company name) per grid operator (`SNB…`).
    """
    operators = []
    for _, element in ElementTree.iterparse(stream):
        if element.tag != "Marktakteur":
            continue
        mastr_nr = element.findtext("MastrNummer") or ""
        bnr = element.findtext("BundesnetzagenturBetriebsnummer") or ""
        if mastr_nr.startswith("SNB") and bnr:
            operators.append((mastr_nr, bnr, element.findtext("Firmenname") or ""))
        element.clear()
    return operators


def fetch_mastr(folder: Path) -> str:
    """Map grid operators to Betriebsnummern from the current MaStR export.

    Args:
        folder: The gazetteer folder.

    Returns:
        The export date (YYYYMMDD).

    Raises:
        SystemExit: If the download page names no export.
    """
    with request(MASTR_PAGE) as response:
        found = MASTR_EXPORT.search(response.read().decode("utf-8", "replace"))
    if not found:
        raise SystemExit(f"error: no Gesamtdatenexport link found on {MASTR_PAGE}")
    # ponytail: 8 MB buffer keeps the request count low (~170 MB of market actor files).
    remote = io.BufferedReader(RemoteFile(found.group(0)), buffer_size=8 << 20)
    rows = []
    with zipfile.ZipFile(remote) as archive:
        for name in archive.namelist():
            if MASTR_MEMBER.fullmatch(name):
                with archive.open(name) as stream:
                    rows += mastr_operators(stream)
    text = io.StringIO()
    writer = csv.writer(text, lineterminator="\n")
    writer.writerow(["mastr_nr", "bnr", "name"])
    writer.writerows(sorted(rows))
    write(folder / FILES["mastr"], text.getvalue().encode("utf-8"))
    return found.group(1)


FETCHERS = {"gn250": fetch_gn250, "vg250": fetch_vg250, "osm": fetch_osm, "mastr": fetch_mastr}


def download(folder: Path, refresh: bool) -> None:
    """Download every missing source (or all, with refresh) and record its snapshot date.

    Args:
        folder: The gazetteer folder.
        refresh: Download even sources that are already there.
    """
    dates_path = folder / "sources.json"
    dates = json.loads(dates_path.read_text(encoding="utf-8")) if dates_path.is_file() else {}
    for name, fetch in FETCHERS.items():
        if refresh or not (folder / FILES[name]).is_file() or name not in dates:
            print(f"Downloading {name} …", file=sys.stderr)
            dates[name] = fetch(folder)
            dates_path.write_text(json.dumps(dates, indent=2) + "\n", encoding="utf-8")
