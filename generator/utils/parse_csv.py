import io
import ipaddress
import logging
import re
import socket
from urllib.parse import parse_qs, urljoin, urlparse

import pandas
import requests
from requests.adapters import HTTPAdapter
from urllib3.connection import HTTPConnection, HTTPSConnection
from urllib3.connectionpool import HTTPConnectionPool, HTTPSConnectionPool
from urllib3.exceptions import ConnectTimeoutError, NameResolutionError, NewConnectionError
from urllib3.util import connection as urllib3_connection

from generator.constants import CSV_FETCH_TIMEOUT_SECONDS, CSV_MAX_BYTES, CSV_MAX_REDIRECTS

logger = logging.getLogger(__name__)

ALLOWED_SCHEMES = ('http', 'https')
NAT64_PREFIX = ipaddress.ip_network('64:ff9b::/96')


class FetchRefused(Exception):
    """The URL, or an address it resolves to, is not one table data may be fetched from."""


def _address_allowed(text):
    ip = ipaddress.ip_address(text.split('%')[0])
    if ip.version == 6:
        if ip in NAT64_PREFIX:
            ip = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
        else:
            ip = ip.ipv4_mapped or ip.sixtofour or ip
    refused = (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
        or not ip.is_global
    )
    return not refused


def _checked_addresses(host, port):
    """Resolve host and return its addresses, refusing the host if any of them is not public."""
    infos = socket.getaddrinfo(host.strip('[]'), port, type=socket.SOCK_STREAM)
    addresses = list(dict.fromkeys(info[4][0] for info in infos))
    for address in addresses:
        if not _address_allowed(address):
            raise FetchRefused(f'{host} resolves to {address}, which is not a public address')
    return addresses


class _CheckedConnectionMixin:
    def _new_conn(self):
        # Connects to the addresses that were checked, so a later DNS answer is never used.
        try:
            addresses = _checked_addresses(self._dns_host, self.port)
        except socket.gaierror as e:
            raise NameResolutionError(self.host, self, e) from e
        error = None
        for address in addresses:
            try:
                return urllib3_connection.create_connection(
                    (address, self.port),
                    self.timeout,
                    source_address=self.source_address,
                    socket_options=self.socket_options,
                )
            except TimeoutError as e:
                raise ConnectTimeoutError(self, f'Connection to {self.host} timed out.') from e
            except OSError as e:
                error = e
        raise NewConnectionError(self, f'Failed to establish a new connection: {error}') from error


class _CheckedHTTPConnection(_CheckedConnectionMixin, HTTPConnection):
    pass


class _CheckedHTTPSConnection(_CheckedConnectionMixin, HTTPSConnection):
    pass


class _CheckedHTTPPool(HTTPConnectionPool):
    ConnectionCls = _CheckedHTTPConnection


class _CheckedHTTPSPool(HTTPSConnectionPool):
    ConnectionCls = _CheckedHTTPSConnection


class _CheckedAdapter(HTTPAdapter):
    def init_poolmanager(self, *args, **kwargs):
        super().init_poolmanager(*args, **kwargs)
        self.poolmanager.pool_classes_by_scheme = {'http': _CheckedHTTPPool, 'https': _CheckedHTTPSPool}


def _session():
    session = requests.Session()
    # Proxy settings from the environment would move name resolution out of this process.
    session.trust_env = False
    adapter = _CheckedAdapter()
    session.mount('http://', adapter)
    session.mount('https://', adapter)
    return session


def _open(session, url):
    """Follow redirects one hop at a time and return the final response with its body unread."""
    for _ in range(CSV_MAX_REDIRECTS + 1):
        if urlparse(url).scheme.lower() not in ALLOWED_SCHEMES:
            raise FetchRefused('only http and https links are allowed')
        response = session.get(url, verify=True, timeout=CSV_FETCH_TIMEOUT_SECONDS, stream=True, allow_redirects=False)
        if not response.is_redirect:
            response.raise_for_status()
            return response
        url = urljoin(response.url, response.headers['location'])
        response.close()
    raise FetchRefused(f'more than {CSV_MAX_REDIRECTS} redirects')


def _read_capped(response):
    chunks = []
    size = 0
    for chunk in response.iter_content(64 * 1024):
        size += len(chunk)
        if size > CSV_MAX_BYTES:
            raise FetchRefused(f'response is larger than {CSV_MAX_BYTES} bytes')
        chunks.append(chunk)
    return b''.join(chunks)


def check_table_url(url):
    """Return (ok, reason) for a table data link, applying every fetch rule without reading the body."""
    try:
        with _session() as session:
            _open(session, url.strip()).close()
    except (requests.RequestException, FetchRefused, ValueError) as e:
        return False, f'{type(e).__name__}: {e}'
    return True, 'ok'


def fetch_csv(url):
    url = url.strip()
    gid = parse_qs(urlparse(url).query).get('gid', [''])[0]
    sheet = f'the Google Sheet (gid {gid})' if gid else 'the Google Sheet'
    try:
        with _session() as session:
            content = _read_capped(_open(session, url))
    except requests.Timeout as e:
        logger.warning('Table data fetch timed out for %r: %s', url, e)
        raise ValueError(
            f"Couldn't load {sheet} for a table: timed out after {CSV_FETCH_TIMEOUT_SECONDS}s. "
            'Check the link and try again.'
        ) from e
    except (requests.RequestException, FetchRefused) as e:
        logger.warning('Table data fetch failed for %r: %s: %s', url, type(e).__name__, e)
        raise ValueError(f"Couldn't load {sheet} for a table. Check the link and try again.") from e
    return content


def markdown_url(markdown: str):
    regexp = r'^\[([^\]]+)\]\(([^\)]+)\)$'
    match = re.search(regexp, markdown)
    if match:
        return {'children': [{'label': 'TextLink', 'innerText': match.group(1), 'link': match.group(2)}]}
    return {'innerText': markdown}


def decode_csv(content: bytes) -> str:
    """The sheet as text. Google publishes UTF-8; anything else is read as Latin-1."""
    try:
        # utf-8-sig also drops a byte order mark, which would end up in the first header.
        return content.decode('utf-8-sig')
    except UnicodeDecodeError:
        return content.decode('ISO-8859-1')


def parse_csv(url):
    # Empty cells are read as missing values and written as empty text.
    s = fetch_csv(url)
    df = pandas.read_csv(io.StringIO(decode_csv(s)))
    df = df.convert_dtypes()
    df = df.astype(str)
    df = df.replace('<NA>', '')
    columns = df.columns
    table_json = dict()
    table_json['label'] = 'Table'
    table_json['src'] = url
    table_json['innerText'] = ''
    table_json['children'] = list()

    table_column_json = dict()
    table_column_json['label'] = 'TableRow'
    table_column_json['children'] = []

    for column in columns:
        table_column_json['children'].append(
            {'label': 'TableHeadCell', 'innerText': str(column) if 'unnamed' not in str(column).lower() else ''}
        )
    table_json['children'].append(table_column_json)

    for _, row in df.iterrows():
        table_row_json = dict()
        table_row_json['label'] = 'TableRow'
        table_row_json['children'] = []

        for column in columns:
            text = str(row[column] * 1)
            addtional_fields = markdown_url(text)
            table_row_json['children'].append({'label': 'TableValueCell', **addtional_fields})

        table_json['children'].append(table_row_json)

    return table_json
