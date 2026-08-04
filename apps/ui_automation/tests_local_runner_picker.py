from unittest import TestCase

from apps.ui_automation.local_runner import LocalScrollCoordinatePicker


class FakeFrame:
    def __init__(self):
        self.evaluate_calls = []

    def evaluate(self, script):
        self.evaluate_calls.append(script)


class FakePage:
    def __init__(self, url='http://example.com/', title=''):
        self.url = url
        self.title_value = title
        self.main_frame = self
        self.child_frame = FakeFrame()
        self.frames = [self.main_frame, self.child_frame]
        self.evaluate_calls = []
        self.hooks = {}
        self.closed = False

    def is_closed(self):
        return self.closed

    def evaluate(self, script):
        self.evaluate_calls.append(script)

    def on(self, event_name, callback):
        self.hooks[event_name] = callback


class FakeContext:
    def __init__(self, pages):
        self.pages = pages


class LocalScrollCoordinatePickerRuntimeTests(TestCase):
    def test_list_pages_syncs_context_pages_and_installs_iframe_listener(self):
        initial_page = FakePage(url='http://example.com/home')
        popup_page = FakePage(url='http://example.com/popup')
        picker = LocalScrollCoordinatePicker()
        picker.context = FakeContext([initial_page, popup_page])
        picker.click_setup_script = 'install-listener'

        payload = picker.list_pages()

        self.assertEqual(len(payload['pages']), 2)
        self.assertEqual(payload['active_page_index'], 1)
        self.assertIs(picker.active_page, popup_page)
        self.assertIn('frameattached', popup_page.hooks)
        self.assertIn('install-listener', popup_page.evaluate_calls)
        self.assertIn('install-listener', popup_page.child_frame.evaluate_calls)
