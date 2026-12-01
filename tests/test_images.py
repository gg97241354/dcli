from io import BytesIO
from threading import Event
import unittest
from unittest.mock import patch

from PIL import Image
import requests
from textual.widgets import Static
from textual.containers import VerticalScroll

from dcinside_cli.errors import DCInsideError
from dcinside_cli.images import ImageCache, download_image, image_to_ascii
from dcinside_cli.parsing import parse_post
from dcinside_cli.tui import DCInsideApp
from test_tui import FakeClient, Store


URL = "https://dcimg2.dcinside.com/viewimage.php?no=example"
REFERER = "https://gall.dcinside.com/board/view/?id=programming&no=103"


def picture(color="white", size=(120, 80)):
    data = BytesIO()
    Image.new("RGB", size, color).save(data, format="PNG")
    return data.getvalue()


class ImageTests(unittest.TestCase):
    def test_dccon_size_uses_site_class_not_asset_dimensions(self):
        post = parse_post('<span class="title_subject">콘</span><div class="write_div">'
                          '<img class="written_dccon" src="//dcimg5.dcinside.com/dccon.php?no=same">'
                          '<img class="written_dccon bigdccon" src="//dcimg5.dcinside.com/dccon.php?no=same">'
                          '<img width="400" src="//dcimg5.dcinside.com/photo.png"></div>', "programming", 1)
        normal, giant, photo = post['content_blocks']
        self.assertEqual(normal['kind'], 'dccon')
        self.assertFalse(normal['is_big'])
        self.assertTrue(giant['is_big'])
        self.assertNotIn('kind', photo)

    def test_body_preserves_image_positions_and_plain_search_text(self):
        post = parse_post('<span class="title_subject">사진</span><div class="write_div">앞<p>문장</p>'
                          '<img src="//dcimg2.dcinside.com/a.png">중간'
                          '<img data-original="/b.png" src="placeholder.png">뒤<script>숨김</script></div>', "programming", 1)
        self.assertEqual(post["content"], "앞\n문장\n중간\n뒤")
        self.assertEqual(post["content_blocks"], [
            {"type": "text", "text": "앞\n문장"}, {"type": "image", "url": "https://dcimg2.dcinside.com/a.png"},
            {"type": "text", "text": "중간"}, {"type": "image", "url": "https://gall.dcinside.com/b.png"},
            {"type": "text", "text": "뒤"}])

    def test_ascii_dimensions_transparency_corruption_and_first_gif_frame(self):
        art = image_to_ascii(picture(), 40)
        self.assertEqual(len(art.splitlines()), 13)
        self.assertTrue(all(line == " " * 40 for line in art.split("\n")))
        self.assertTrue(art.isascii())
        tall = image_to_ascii(picture(size=(100, 1000)), 80, max_rows=20)
        self.assertEqual(len(tall.splitlines()), 20)
        self.assertEqual(len(tall.splitlines()[0]), 4)
        transparent = BytesIO()
        Image.new("RGBA", (4, 4), (255, 255, 255, 0)).save(transparent, format="PNG")
        self.assertEqual(image_to_ascii(transparent.getvalue(), 4), "    \n    ")
        animation = BytesIO()
        Image.new("RGB", (4, 4), "white").save(animation, format="GIF", save_all=True,
            append_images=[Image.new("RGB", (4, 4), "black")], duration=100, loop=0)
        self.assertEqual(image_to_ascii(animation.getvalue(), 4), "    \n    ")
        with self.assertRaises(DCInsideError):
            image_to_ascii(b"not an image", 40)
        with patch("dcinside_cli.images.MAX_IMAGE_PIXELS", 3), self.assertRaises(DCInsideError):
            image_to_ascii(picture(size=(2, 2)), 40)

    def test_white_composite_then_inversion_for_black_and_partial_alpha(self):
        self.assertEqual(image_to_ascii(picture('black', (4,4)),4), '@@@@\n@@@@')
        data = BytesIO()
        Image.new('RGBA',(4,4),(0,0,0,128)).save(data,format='PNG')
        # Black at half alpha becomes ~127 on white, then ~128 after inversion.
        self.assertEqual(image_to_ascii(data.getvalue(),4),'====\n====')

    def test_cache_evicts_least_recently_used_and_stays_bounded(self):
        cache = ImageCache(6)
        cache.put("a", b"123")
        cache.put("b", b"456")
        self.assertEqual(cache.get("a"), b"123")
        cache.put("c", b"789")
        self.assertIsNone(cache.get("b"))
        cache.put("oversize", b"1234567")
        self.assertLessEqual(cache.size, 6)
        self.assertIsNone(cache.get("oversize"))


class ImageResponse:
    def __init__(self, data=b"image", status=200, headers=None):
        self.data, self.status_code, self.headers = data, status, headers or {}
    def __enter__(self): return self
    def __exit__(self, *_): pass
    def raise_for_status(self):
        if self.status_code >= 400: raise requests.HTTPError()
    def iter_content(self, *_):
        yield self.data


class ImageSession:
    def __init__(self, *responses): self.responses, self.calls = list(responses), []
    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        response = self.responses.pop(0)
        if isinstance(response, Exception): raise response
        return response


class DownloadTests(unittest.TestCase):
    def test_referer_redirect_and_cancel(self):
        session = ImageSession(ImageResponse(status=302, headers={"Location": "https://dcimg1.dcinside.com/real.png"}), ImageResponse())
        self.assertEqual(download_image(session, URL, REFERER), b"image")
        self.assertEqual(session.calls[-1][1]["headers"]["Referer"], REFERER)
        stop = Event(); stop.set()
        with self.assertRaisesRegex(DCInsideError, "취소"):
            download_image(ImageSession(), URL, REFERER, cancel_event=stop)

    def test_bad_hosts_redirects_large_streams_and_http_errors(self):
        for url in ("file:///etc/test", "https://localhost/image", "https://dcinside.com.example.org/a", "https://user@dcinside.com/a"):
            with self.subTest(url=url), self.assertRaises(DCInsideError):
                download_image(ImageSession(), url, REFERER)
        session = ImageSession(ImageResponse(status=302, headers={"Location": "http://127.0.0.1/a"}))
        with self.assertRaises(DCInsideError): download_image(session, URL, REFERER)
        self.assertEqual(len(session.calls), 1)
        for response in (ImageResponse(headers={"Content-Length": "9"}), ImageResponse(b"123456789"), ImageResponse(status=403), requests.Timeout()):
            with self.subTest(response=response), patch("dcinside_cli.images.MAX_IMAGE_BYTES", 8), self.assertRaises(DCInsideError):
                download_image(ImageSession(response), URL, REFERER)


class ImageStore(Store):
    def __init__(self):
        super().__init__()
        self.started, self.release = Event(), Event()
        self.release.set()
        self.broken_first = False
    def factory(self): return ImageClient(self)


class ImageClient(FakeClient):
    def post(self, gallery, post_id):
        result = super().post(gallery, post_id)
        if post_id == 103:
            result["content_blocks"] = [{"type": "text", "text": "먼저 보이는 텍스트"},
                {"type": "image", "url": URL}, {"type": "text", "text": "중간 텍스트"},
                {"type": "image", "url": URL + "2"}, {"type": "text", "text": "끝 텍스트\n" + "뒤 문장\n" * 100}]
            result["source_url"] = REFERER
        return result
    def image(self, url, referer):
        self.store.calls.append(("image", url, referer))
        self.store.started.set()
        if not self.store.release.wait(8): raise RuntimeError("Test image gate timed out")
        if self.store.broken_first and url == URL: raise DCInsideError("모의 이미지 실패")
        return picture()


class ImageInteractionTests(unittest.IsolatedAsyncioTestCase):
    async def test_comment_double_ascii_loads_with_individual_sizes_and_fits_narrow_reader(self):
        store=ImageStore()
        comments=[{'author':'독자','text':'(예시/왼쪽)(예시/오른쪽)','is_reply':True,
                   'dccons':[{'url':URL,'is_big':True},{'url':URL+'2','is_big':False}]}]
        app=DCInsideApp(client_factory=store.factory)
        with patch.object(ImageClient,'comments',return_value=comments):
            async with app.run_test(size=(120,44)) as pilot:
                await self.settle(app,pilot)
                app.open_detail('programming',103,'comments')
                await self.settle(app,pilot)
                text=str(app.query_one('#reader',Static).content)
                self.assertIn('ㄴ 독자',text)
                self.assertIn('[더블콘 · 왼쪽 / 오른쪽]',text)
                self.assertNotIn('로드중...',text)
                blocks=app.image_blocks()
                widths=[app.image_results[app.image_key(b)][0] for b in blocks]
                self.assertGreater(widths[0],widths[1])
                self.assertLessEqual(sum(widths)+2,app.image_columns())
                self.assertEqual(len(app.image_results),2)

    async def test_dccon_sizes_shared_download_and_no_loading_flash_on_resize(self):
        store = ImageStore()
        original = ImageClient.post
        def post(client, gallery, post_id):
            result = original(client, gallery, post_id)
            result['content_blocks'] = [
                {'type':'image','url':URL,'kind':'dccon','is_big':False},
                {'type':'image','url':URL,'kind':'dccon','is_big':True}]
            return result
        app = DCInsideApp(client_factory=store.factory)
        with patch.object(ImageClient, 'post', post):
            async with app.run_test(size=(140,44)) as pilot:
                await self.settle(app,pilot)
                app.open_detail('programming',103)
                await self.settle(app,pilot)
                widths = {key[1]:value[0] for key,value in app.image_results.items()}
                self.assertEqual(widths[False],18)
                self.assertEqual(widths[True],27)
                self.assertEqual(sum(call[0]=='image' for call in store.calls),1)
                self.assertIn('[더블콘 · 왼쪽 / 오른쪽]',str(app.query_one('#reader',Static).content))
                self.assertIn('대왕콘',str(app.query_one('#reader',Static).content))
                app.image_width = 10
                self.assertNotIn('로드중...',app.post_text(app.post_data))
                widget=app.query_one('#reader',Static)
                current=str(widget.content)
                with patch.object(widget,'update',wraps=widget.update) as update:
                    app.reader(current,reset_scroll=False)
                    app.reader(current,reset_scroll=False)
                    update.assert_not_called()

    async def settle(self, app, pilot):
        # Image startup is deferred until layout; wait through that refresh
        # and the coalesced image/resize timers as well as current workers.
        for _ in range(3):
            await pilot.pause(0.16)
            await app.workers.wait_for_complete()
        await pilot.pause(0.1)

    async def wait_image_started(self, store, pilot):
        for _ in range(50):
            if store.started.is_set(): return
            await pilot.pause(0.02)
        self.fail("Image loading did not start")

    async def test_text_first_placeholder_inline_completion_scroll_and_resize_cache(self):
        store = ImageStore(); store.release.clear()
        app = DCInsideApp(client_factory=store.factory)
        try:
            async with app.run_test(size=(140, 44)) as pilot:
                await self.settle(app, pilot)
                app.open_detail("programming", 103)
                await self.wait_image_started(store, pilot)
                text = str(app.query_one("#reader", Static).content)
                self.assertIn("먼저 보이는 텍스트", text)
                self.assertIn("[이미지 1] 로드중...", text)
                self.assertIn("끝 텍스트", text)
                # Inputs remain responsive while the network request is blocked.
                await pilot.click("#query"); await pilot.press("x")
                scroller = app.query_one("#reader-scroll", VerticalScroll)
                scroller.scroll_to(y=5, animate=False)
                await pilot.pause()
                store.release.set()
                await self.settle(app, pilot)
                text = str(app.query_one("#reader", Static).content)
                self.assertNotIn("로드중...", text)
                self.assertLess(text.index("[이미지 1]"), text.index("중간 텍스트"))
                self.assertGreater(scroller.scroll_y, 0)
                original_width = app.image_results[URL][0]
                await pilot.resize_terminal(200, 44)
                await self.settle(app, pilot)
                self.assertGreater(app.image_results[URL][0], original_width)
                self.assertLessEqual(len(app.image_results[URL][1].splitlines()[0]), app.query_one("#reader").content_size.width)
                await pilot.click("#show-comments"); await self.settle(app, pilot)
                await pilot.click("#show-post"); await self.settle(app, pilot)
                self.assertEqual(sum(call[0] == "image" for call in store.calls), 2)
        finally:
            store.release.set()

    async def test_failure_keeps_text_and_other_images(self):
        store = ImageStore(); store.broken_first = True
        app = DCInsideApp(client_factory=store.factory)
        async with app.run_test(size=(140, 44)) as pilot:
            await self.settle(app, pilot)
            app.open_detail("programming", 103)
            await self.settle(app, pilot)
            text = str(app.query_one("#reader", Static).content)
            self.assertIn("모의 이미지 실패", text)
            self.assertIn("끝 텍스트", text)
            self.assertIn(URL + "2", app.image_results)

    async def test_late_image_cannot_replace_new_post_or_comments(self):
        for view in ("post", "comments"):
            with self.subTest(view=view):
                store = ImageStore(); store.release.clear()
                app = DCInsideApp(client_factory=store.factory)
                try:
                    async with app.run_test(size=(140, 44)) as pilot:
                        await self.settle(app, pilot)
                        app.open_detail("programming", 103)
                        await self.wait_image_started(store, pilot)
                        app.open_detail("programming", 102 if view == "post" else 103, view)
                        store.release.set()
                        await self.settle(app, pilot)
                        text = str(app.query_one("#reader", Static).content)
                        self.assertIn("선택한 게시글 102" if view == "post" else "댓글 2개", text)
                        self.assertNotIn("[이미지", text)
                        self.assertNotIn(URL, app.image_results)
                finally:
                    store.release.set()

