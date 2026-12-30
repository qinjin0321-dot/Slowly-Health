"""Read public GitHub desktop release information without the REST API."""

from html.parser import HTMLParser
from urllib.parse import urlsplit

from desktop_update import EXE_NAME, MAX_EXE_BYTES, RELEASES, SHA256, SIGNATURE_NAME, TAG_PREFIX, version_parts


_ASSET_LIMITS = {EXE_NAME: MAX_EXE_BYTES, SIGNATURE_NAME: 1024}
_MISSING_ASSETS = 'GitHub 发布页缺少可验证的 Windows 程序或签名附件。'


class _PublicReleasePage(HTMLParser):
    def __init__(self, fragment_url):
        super().__init__()
        self.fragment_url = fragment_url
        self.fragment_count = 0
        self.prerelease = False

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == 'include-fragment' and attributes.get('src') == self.fragment_url:
            self.fragment_count += 1
        if tag == 'span' and {'Label--warning', 'Label--large'}.issubset((attributes.get('class') or '').split()):
            self.prerelease = True


class _AssetList(HTMLParser):
    def __init__(self, asset_paths):
        super().__init__()
        self.asset_paths = asset_paths
        self.rows = []
        self.digests = {}

    def handle_starttag(self, tag, attrs):
        if tag == 'li':
            self.rows.append(([], []))
        elif self.rows and tag in ('a', 'clipboard-copy'):
            links, digests = self.rows[-1]
            attributes = dict(attrs)
            if tag == 'a':
                links.append(attributes.get('href'))
            else:
                digests.append(attributes.get('value'))

    def handle_endtag(self, tag):
        if tag != 'li' or not self.rows:
            return
        links, digests = self.rows.pop()
        candidates = [self.asset_paths[link] for link in links if link in self.asset_paths]
        if not candidates:
            return
        if len(links) != 1 or len(digests) != 1:
            raise ValueError(_MISSING_ASSETS)
        name = candidates[0]
        digest = digests[0]
        if (name in self.digests or not digest or not digest.startswith('sha256:')
                or not SHA256.fullmatch(digest[7:])):
            raise ValueError(_MISSING_ASSETS)
        self.digests[name] = digest


def web_release_assets(tag, read_remote, exact_asset_size):
    if not isinstance(tag, str) or not tag.startswith(TAG_PREFIX):
        raise ValueError('GitHub 桌面版标签不正确。')
    version_parts(tag[len(TAG_PREFIX):])
    fragment_url = f'{RELEASES}/expanded_assets/{tag}'
    release_page = _PublicReleasePage(fragment_url)
    release_page.feed(read_remote(f'{RELEASES}/tag/{tag}', 512 * 1024).decode('utf-8'))
    release_page.close()
    if release_page.prerelease or release_page.fragment_count != 1:
        raise ValueError('GitHub 发布页尚未确认这是可安装的桌面正式版。')

    urls = {name: f'{RELEASES}/download/{tag}/{name}' for name in _ASSET_LIMITS}
    fragment = read_remote(fragment_url, 128 * 1024)
    assets = _AssetList({urlsplit(url).path: name for name, url in urls.items()})
    assets.feed(fragment.decode('utf-8'))
    assets.close()
    if assets.rows or assets.digests.keys() != urls.keys():
        raise ValueError(_MISSING_ASSETS)

    release_assets = []
    for name, url in urls.items():
        max_size = _ASSET_LIMITS[name]
        size = exact_asset_size(url, max_size)
        if type(size) is not int or not 0 < size <= max_size:
            raise ValueError('GitHub 附件未提供可验证的文件大小。')
        release_assets.append({'name': name, 'state': 'uploaded', 'browser_download_url': url,
                               'size': size, 'digest': assets.digests[name]})
    return release_assets


class _ReleaseNotes(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []
        self.hidden = None

    def handle_starttag(self, tag, attrs):
        if self.hidden:
            return
        if tag in ('script', 'style'):
            self.hidden = tag
        elif tag == 'li':
            self.parts.append('\n- ')
        elif tag in ('br', 'p', 'div', 'h1', 'h2', 'h3', 'h4', 'blockquote', 'pre'):
            self.parts.append('\n')

    def handle_endtag(self, tag):
        if self.hidden:
            if self.hidden == tag:
                self.hidden = None
        elif tag in ('li', 'p', 'div', 'h1', 'h2', 'h3', 'h4', 'blockquote', 'pre'):
            self.parts.append('\n')

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def readable_atom_notes(raw):
    if not raw:
        return ''
    parser = _ReleaseNotes()
    parser.feed(raw[:32 * 1024])
    parser.close()
    lines = (' '.join(line.split()) for line in ''.join(parser.parts).splitlines())
    return '\n'.join(line for line in lines if line)[:4000]
