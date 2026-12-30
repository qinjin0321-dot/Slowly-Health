import unittest
from unittest.mock import Mock, call
from urllib.parse import urlsplit

from desktop_release_web import readable_atom_notes, web_release_assets
from desktop_update import EXE_NAME, MAX_EXE_BYTES, RELEASES, SIGNATURE_NAME, exact_asset


TAG = 'desktop-v2.7.1'
FRAGMENT_URL = f'{RELEASES}/expanded_assets/{TAG}'
PUBLIC_RELEASE = f'<include-fragment loading="lazy" src="{FRAGMENT_URL}"></include-fragment>'
PROGRAM_DIGEST = 'a' * 64
SIGNATURE_DIGEST = 'b' * 64


def release_row(name, digest):
    path = urlsplit(f'{RELEASES}/download/{TAG}/{name}').path
    return f'<li><div><a href="{path}">{name}</a><clipboard-copy value="sha256:{digest}"></clipboard-copy></div></li>'


class DesktopReleaseWebTests(unittest.TestCase):
    def test_public_assets_pass_existing_release_validation(self):
        fragment = (
            '<ul>' + release_row('SlowlyHealth-Setup.exe', 'c' * 64)
            + release_row(EXE_NAME, PROGRAM_DIGEST) + release_row(SIGNATURE_NAME, SIGNATURE_DIGEST) + '</ul>'
        )
        read_remote = Mock(side_effect=(PUBLIC_RELEASE.encode(), fragment.encode()))
        exact_size = Mock(side_effect=(15_219_357, 384))

        metadata = {'assets': web_release_assets(TAG, read_remote, exact_size)}
        package = exact_asset(metadata, TAG, EXE_NAME, MAX_EXE_BYTES)
        signature = exact_asset(metadata, TAG, SIGNATURE_NAME, 1024)

        self.assertEqual((package.size, package.digest), (15_219_357, PROGRAM_DIGEST))
        self.assertEqual((signature.size, signature.digest), (384, SIGNATURE_DIGEST))
        self.assertEqual(read_remote.call_args_list, [call(f'{RELEASES}/tag/{TAG}', 512 * 1024),
                                                       call(FRAGMENT_URL, 128 * 1024)])
        self.assertEqual(exact_size.call_args_list, [call(package.url, MAX_EXE_BYTES), call(signature.url, 1024)])

    def test_prerelease_and_tag_only_pages_cannot_offer_installation(self):
        pages = (
            PUBLIC_RELEASE + '<span class="Label Label--warning Label--large">Pre-release</span>',
            '<h1>desktop-v2.7.1</h1>',
            PUBLIC_RELEASE.replace(TAG, 'desktop-v2.7.0'),
        )
        for page in pages:
            with self.subTest(page=page):
                read_remote = Mock(return_value=page.encode())
                exact_size = Mock()
                with self.assertRaises(ValueError):
                    web_release_assets(TAG, read_remote, exact_size)
                read_remote.assert_called_once_with(f'{RELEASES}/tag/{TAG}', 512 * 1024)
                exact_size.assert_not_called()

    def test_unrelated_and_ambiguous_metadata_cannot_trigger_asset_requests(self):
        program = release_row(EXE_NAME, PROGRAM_DIGEST)
        signature = release_row(SIGNATURE_NAME, SIGNATURE_DIGEST)
        invalid_rows = (
            program + program + signature,
            program + release_row(SIGNATURE_NAME, 'not-a-digest'),
            program + signature.replace('href="/', 'href="https://example.invalid/'),
        )
        for rows in invalid_rows:
            with self.subTest(rows=rows):
                exact_size = Mock()
                with self.assertRaises(ValueError):
                    web_release_assets(TAG, Mock(side_effect=(PUBLIC_RELEASE.encode(), rows.encode())), exact_size)
                exact_size.assert_not_called()

    def test_unverifiable_asset_lengths_fail_closed(self):
        rows = release_row(EXE_NAME, PROGRAM_DIGEST) + release_row(SIGNATURE_NAME, SIGNATURE_DIGEST)
        for size in (None, 0, True, MAX_EXE_BYTES + 1):
            with self.subTest(size=size), self.assertRaises(ValueError):
                web_release_assets(TAG, Mock(side_effect=(PUBLIC_RELEASE.encode(), rows.encode())),
                                   Mock(return_value=size))

    def test_atom_notes_are_bounded_plain_text(self):
        notes = '<p>更新 <code>托盘</code> &amp; 图标</p><script>隐藏</script><ul><li>修复<br>网络</li></ul>'
        self.assertEqual(readable_atom_notes(notes), '更新 托盘 & 图标\n- 修复\n网络')
        self.assertEqual(readable_atom_notes(None), '')
        self.assertEqual(len(readable_atom_notes('<p>' + '长' * 5000 + '</p>')), 4000)
