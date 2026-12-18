"""Offline Chrome tests. Run python -m unittest discover -s tests -p test_playground.py"""

import base64
import hashlib
import json
import os
import runpy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import quote

from selenium import webdriver
from selenium.webdriver.support.ui import WebDriverWait

import test_business as suite


PLAYGROUND = """
<meta charset="utf-8">
<button aria-pressed="true">Full body</button>
<button type="submit">Try on</button>
<div class="s3-business-playground">
  <input type="file" hidden><input type="file" hidden><img id="preview">
  <section class="s3-business-playground__quality">
    <div role="group">
      <button aria-pressed="false">Turbo</button>
      <button aria-pressed="true">Standard</button>
      <button aria-pressed="false">Premium</button>
    </div>
    <label><input id="advanced" type="checkbox">Advanced</label>
  </section>
  <section class="s3-business-playground__category">
    <div role="group">
      <button aria-pressed="true">Upper</button>
      <button aria-pressed="false">Lower</button>
      <button aria-pressed="false"><span>Full body</span></button>
    </div>
    <span><span><input id="flat" type="checkbox"></span><label for="flat">Flat-lay garment</label></span>
  </section>
  <section class="s3-business-playground__submit"><button id="generate">Try on</button></section>
  <section class="s3-business-playground__result"><div id="output" aria-busy="false"></div></section>
</div>
<script>
  window.clicks = [];
  document.addEventListener('click', event => {
    const button = event.target.closest('button');
    if (!button) return;
    clicks.push(button.textContent);
    if (!button.hasAttribute('aria-pressed')) return;
    const group = button.parentElement;
    // Replace the group after a poll, as in a delayed React render.
    setTimeout(() => {
      for (const other of group.children) other.setAttribute('aria-pressed', other === button);
      group.replaceWith(group.cloneNode(true));
    }, 350);
  });
  const canvas = document.createElement('canvas');
  canvas.width = canvas.height = 200;
  document.querySelector('#preview').src = canvas.toDataURL();
  document.querySelector('#generate').onclick = () => {
    const output = document.querySelector('#output');
    const files = Array.from(document.querySelectorAll('input[type=file]'));
    if (!files.every(input => input.files.length)) return;
    output.ariaBusy = 'true';
    const context = canvas.getContext('2d');
    context.fillStyle = document.querySelector('.s3-business-playground__category [aria-pressed=true]')
        .textContent === 'Upper' ? 'red' : 'blue';
    context.fillRect(0, 0, canvas.width, canvas.height);
    const image = new Image();
    image.src = canvas.toDataURL();
    output.replaceChildren(image);
    output.ariaBusy = 'false';
  };
</script>
"""

ADVANCED_PANEL = """
<section id="settings" hidden>
  <h2>Advanced mode</h2>
  <label><input type="checkbox" id="segmentation">segmentation_free</label>
  <label for="mode">Premium mode</label>
  <span><input type="checkbox" role="switch" id="mode"></span>
  <label for="description">Item description</label>
  <textarea id="description">Original description</textarea>
  <label for="instructions">Prompt</label>
  <textarea id="instructions" disabled></textarea>
  <textarea aria-hidden="true" aria-label="Prompt" style="visibility:hidden"></textarea>
</section>
<script>
  const advanced = document.querySelector('#advanced');
  const mode = document.querySelector('#mode');
  const field = document.querySelector('#instructions');
  advanced.onchange = () => {
    clicks.push('Advanced');
    document.querySelectorAll('.s3-business-playground__quality button')
      .forEach(b => b.disabled = advanced.checked);
    setTimeout(() => document.querySelector('#settings').hidden = !advanced.checked, 50);
  };
  mode.onchange = () => {
    clicks.push('Premium mode');
    field.disabled = !mode.checked;
  };
  field.oninput = () => {
    clicks.push('Prompt');
    window.sentPrompt = field.value;
    field.replaceWith(field.cloneNode(true));
  };
</script>
"""


class GenerationProfileTest(unittest.TestCase):
    def profile(self, prompt, premium='false', profile='default', turbo='false'):
        with patch.dict(os.environ, TEST_GENERATION_PROFILE=profile, TEST_PREMIUM_PROMPT=prompt,
                        TEST_PREMIUM=premium, TEST_TURBO=turbo):
            return runpy.run_path(suite.__file__)['GENERATION_PROFILE']

    def test_default_profile_promotes_a_custom_prompt(self):
        for premium in ('true', 'false'):
            self.assertEqual(self.profile('Preserve the hem.', premium), 'advanced_premium')
            self.assertEqual(self.profile('  ', premium), 'default')
        self.assertEqual(self.profile('', profile='advanced_premium'), 'advanced_premium')

    def test_incompatible_prompt_settings_are_rejected(self):
        with self.assertRaisesRegex(ValueError, 'TURBO'):
            self.profile('Preserve the hem.', turbo='true')
        with self.assertRaisesRegex(ValueError, 'segmentation_free'):
            self.profile('Preserve the hem.', profile='advanced_segmentation_free_30')


class PlaygroundTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        options = webdriver.ChromeOptions()
        options.add_argument('--headless=new')
        options.add_argument('--disable-background-networking')
        if os.getenv('CHROME_BIN'):
            options.binary_location = os.environ['CHROME_BIN']
        cls.driver = webdriver.Chrome(options=options)
        cls.addClassCleanup(cls.driver.quit)

    def load(self, html):
        self.driver.get('data:text/html;charset=utf-8,' + quote(html))

    def test_advanced_premium_prompt_and_session_reuse(self):
        self.load(PLAYGROUND + ADVANCED_PANEL)
        prompt = "Keep the jacket's length.\nŻakiet w kratę — $5 \"buttons\"."
        with patch.multiple(suite, GENERATION_PROFILE='advanced_premium', PREMIUM_PROMPT=prompt,
                            TURBO_ENABLED=False, FLAT_ENABLED=False):
            for premium in (False, True):
                with patch.object(suite, 'PREMIUM_ENABLED', premium):
                    meta = dict(generation_profile_requested='advanced_premium', garment_mode_requested='upper')
                    state = suite.configure_generation_options(self.driver, meta)
                self.assertTrue(meta['advanced_enabled'])
                self.assertTrue(meta['premium_requested'])
                self.assertTrue(meta['premium_mode_enabled'])
                self.assertTrue(meta['premium_prompt_applied'])
                self.assertEqual(meta['premium_prompt_sha256'], hashlib.sha256(prompt.encode()).hexdigest())
                self.assertNotIn(prompt, meta.values())
                self.assertEqual(meta['quality_mode_selected'], 'premium')
                self.assertEqual(state['quality_mode_state_source'], 'premium_mode_switch')
                self.assertIs(state['turbo_enabled'], False)
        self.assertEqual(self.driver.execute_script('return clicks'), ['Advanced', 'Premium mode', 'Prompt'])
        self.assertEqual(self.driver.execute_script('return window.sentPrompt'), prompt)
        self.assertFalse(self.driver.execute_script("return document.querySelector('#segmentation').checked"))
        self.assertEqual(self.driver.execute_script("return document.querySelector('#description').value"),
                         'Original description')

    def test_advanced_premium_blank_prompt_clears_previous_value(self):
        self.load(PLAYGROUND + ADVANCED_PANEL.replace('Premium mode', 'Tryb premium'))
        self.driver.execute_script("document.querySelector('#instructions').value = 'old prompt'")
        state = suite.ensure_advanced_premium_settings(self.driver, '')
        self.assertTrue(state['premium_mode_enabled'])
        self.assertFalse(state['premium_prompt_applied'])
        self.assertEqual(self.driver.execute_script('return window.sentPrompt'), '')

    def test_advanced_premium_stops_if_switch_or_prompt_is_unavailable(self):
        for html, error in [
            (ADVANCED_PANEL.replace('id="mode"', 'id="mode" disabled'), 'disabled'),
            (ADVANCED_PANEL.replace('>Prompt</label>', '>Other</label>'), 'Prompt missing'),
            (ADVANCED_PANEL.replace('field.disabled = !mode.checked', 'field.disabled = true'), 'Prompt disabled'),
            (ADVANCED_PANEL.replace('field.replaceWith(field.cloneNode(true))', "field.value = ''"), 'persist'),
        ]:
            with self.subTest(error=error):
                self.load(PLAYGROUND + html)
                with patch.object(suite, 'WebDriverWait', return_value=WebDriverWait(self.driver, 0.6, 0.05)):
                    with self.assertRaisesRegex(Exception, error):
                        suite.ensure_advanced_premium_settings(self.driver, 'test instructions')
                self.assertNotIn('Try on', self.driver.execute_script('return clicks'))

    def test_premium_try_on_with_shared_session(self):
        self.load(PLAYGROUND)
        self.assertEqual(suite.get_result_image_sources(self.driver), set())
        session = {'playground_ready': True}
        with tempfile.TemporaryDirectory() as folder, patch.multiple(
            suite, PREMIUM_ENABLED=True, TURBO_ENABLED=False, FLAT_ENABLED=False,
            GENERATION_PROFILE='default', GENERATION_RESULT_TIMEOUT=2, GENERATION_RETRY_COUNT=0,
            open_authenticated_playground=Mock(side_effect=AssertionError('offline only')),
        ):
            photo = Path(folder) / 'photo.png'
            src = self.driver.execute_script("return document.querySelector('#preview').src")
            photo.write_bytes(base64.b64decode(src.split(',')[1]))
            person = dict(person_path=str(photo), person_name=photo.name, gender='women',
                          clothes_folder=folder, preselected_garment_path=str(photo))
            for number, mode in enumerate(('upper', 'full'), 1):
                config = dict(key=mode, label=mode, site_mode=mode, results_folder=folder)
                self.assertTrue(suite.test_single_model_wait_optimized(
                    number, person, config, driver=self.driver, session_state=session,
                    user={'email': 'offline@example.invalid'},
                ))
                path = next(Path(folder).glob(f'test_{number}_*/metadata.json'))
                meta = json.loads(path.read_text())
                self.assertEqual(meta['garment_mode_selected'], mode)
                self.assertEqual(meta['quality_mode_selected'], 'premium')
                self.assertIs(meta['flat_enabled'], False)
                self.assertTrue(Path(meta['result_path']).is_file())
        self.assertEqual(self.driver.execute_script('return clicks'),
                         ['Premium', 'Try on', 'Full body', 'Try on'])

    def test_polish_controls_and_flat_toggle(self):
        html = PLAYGROUND
        for name, translation in [('Upper', 'Góra'), ('Lower', 'Dół'), ('Full body', 'Całość'),
                                  ('Flat-lay garment', 'Ubranie na płasko'), ('Try on', 'Przymierz')]:
            html = html.replace(name, translation)
        self.load(html)
        for mode in ('lower', 'full', 'upper'):
            state = suite.ensure_garment_site_mode(self.driver, mode)
            self.assertEqual(state['selected_label'], mode)
        suite.ensure_turbo_generation_setting(self.driver)
        self.assertEqual(suite.read_generation_option_state(self.driver)['quality_mode_selected'], 'turbo')
        for enabled in (True, True, False):
            self.assertIs(suite.ensure_flat_generation_setting(self.driver, enabled), enabled)
        self.assertFalse(self.driver.execute_script("return document.querySelector('#advanced').checked"))
        button = suite.find_button_safe(self.driver, suite.GENERATE_BUTTON_TEXTS)
        self.assertEqual(button.get_attribute('id'), 'generate')
        self.assertEqual(self.driver.execute_script('return clicks'), ['Dół', 'Całość', 'Góra', 'Turbo'])

    def test_legacy_tabs_and_flat_label(self):
        self.load("""
            <div role="tab" aria-selected="true">Upper</div>
            <div role="tab" aria-selected="false"
                 onclick="this.previousElementSibling.ariaSelected='false';this.ariaSelected='true'">Full</div>
            <label><input type="checkbox">Flat</label>
        """)
        state = suite.ensure_garment_site_mode(self.driver, 'full')
        self.assertEqual(state['state_source'], 'aria-selected')
        self.assertTrue(suite.ensure_flat_generation_setting(self.driver, True))

    def test_delayed_flat_switch_is_clicked_once(self):
        self.load("""
            <section class="s3-business-playground__category">
              <button role="switch" aria-label="Flat‑lay garment" aria-checked="false"
                      onclick="window.changes++; setTimeout(() => this.ariaChecked='true', 400)">
                Toggle
              </button>
            </section>
            <script>window.changes = 0</script>
        """)
        self.assertTrue(suite.ensure_flat_generation_setting(self.driver, True))
        self.assertEqual(self.driver.execute_script('return changes'), 1)

    def test_missing_flat_and_disabled_category_stop_before_generation(self):
        self.load(PLAYGROUND)
        self.driver.execute_script("""
            document.querySelector('#flat').remove();
            document.querySelector('.s3-business-playground__category button:last-child').disabled = true;
        """)
        with patch.object(suite, 'WebDriverWait', return_value=WebDriverWait(self.driver, 0.1, 0.05)):
            with self.assertRaisesRegex(Exception, 'disabled'):
                suite.ensure_garment_site_mode(self.driver, 'full')
            with self.assertRaisesRegex(Exception, 'missing'):
                suite.ensure_flat_generation_setting(self.driver, False)
        self.assertEqual(self.driver.execute_script('return clicks'), [])

    def test_result_activity_is_scoped_to_the_playground(self):
        self.load(PLAYGROUND + '<div role="progressbar">Unrelated spinner</div>')
        self.assertFalse(suite.is_generation_still_running(self.driver))
        self.driver.execute_script("document.querySelector('#output').ariaBusy = 'true'")
        self.assertTrue(suite.is_generation_still_running(self.driver))

    def test_ambiguous_controls_are_not_clicked(self):
        self.load(PLAYGROUND)
        self.driver.execute_script("""
            const category = document.querySelector('.s3-business-playground__category');
            category.insertAdjacentHTML('beforeend',
                '<button>Full body</button><label><input type="checkbox">Flat</label>');
        """)
        with patch.object(suite, 'WebDriverWait', return_value=WebDriverWait(self.driver, 0.1, 0.05)):
            with self.assertRaisesRegex(Exception, 'ambiguous'):
                suite.ensure_garment_site_mode(self.driver, 'full')
            with self.assertRaisesRegex(Exception, 'ambiguous'):
                suite.ensure_flat_generation_setting(self.driver, True)
        self.assertEqual(self.driver.execute_script('return clicks'), [])
        self.assertFalse(self.driver.execute_script("return !!document.querySelector('input:checked')"))
