import re

from django import forms
from django.contrib import messages
from django.contrib.messages.storage.base import Message
from django.template.loader import render_to_string
from django.test import SimpleTestCase

from . import bootstrap


class BootstrapTestForm(forms.Form):
    name = forms.CharField(widget=bootstrap.TextInput(attrs={'class': 'extra'}))
    hidden = forms.CharField(widget=forms.HiddenInput())
    accept = forms.BooleanField(widget=bootstrap.CheckboxInput())
    choice = forms.ChoiceField(choices=[('a', 'A'), ('b', 'B')], widget=bootstrap.RadioSelect())


class AddClassTest(SimpleTestCase):
    def test_adds_each_class_once_and_always_returns_a_string(self):
        self.assertEqual(bootstrap.add_class_to_css_class('a  b', 'b c'), 'a b c')
        self.assertEqual(bootstrap.add_class_to_css_class('a b', 'a'), 'a b')
        self.assertEqual(bootstrap.add_class_to_css_class('a', ''), 'a')


class BootstrapBoundFieldTest(SimpleTestCase):
    """settings.FORM_RENDERER marks fields with errors with Bootstrap's is-invalid (sso.forms.renderers)."""

    def test_field_with_error_gets_is_invalid_and_keeps_its_classes(self):
        form = BootstrapTestForm(data={})
        html = str(form['name'])
        self.assertIn('class="extra form-control is-invalid"', html)
        self.assertNotIn('is-invalid', str(form['hidden']))

    def test_checkbox_and_radio_have_one_class_attribute_with_is_invalid(self):
        form = BootstrapTestForm(data={})
        for name in ['accept', 'choice']:
            html = str(form[name])
            self.assertIn('class="form-check-input is-invalid"', html)
            for input_tag in re.findall(r'<input[^>]*>', html):
                self.assertEqual(input_tag.count('class='), 1, input_tag)

    def test_error_and_help_text_have_the_ids_of_aria_describedby(self):
        form = BootstrapTestForm(data={})
        form.fields['name'].help_text = 'Help'
        html = render_to_string('include/_field.html', {'field': form['name']})
        self.assertIn('aria-describedby="id_name_helptext id_name_error"', html)
        self.assertIn('id="id_name_error"', html)
        self.assertIn('id="id_name_helptext"', html)

    def test_field_without_error_is_unchanged(self):
        form = BootstrapTestForm(data={'name': 'x', 'hidden': 'y', 'accept': 'on', 'choice': 'a'})
        self.assertIn('class="extra form-control"', str(form['name']))

    def test_field_template_shows_the_error_as_invalid_feedback(self):
        form = BootstrapTestForm(data={})
        html = render_to_string('include/_field.html', {'field': form['name']})
        self.assertIn('<div class="invalid-feedback d-block" id="id_name_error">', html)
        self.assertNotIn('has-error', html)


class MessageTagsTest(SimpleTestCase):
    def test_error_message_gets_the_bootstrap_tag_danger(self):
        self.assertEqual(Message(messages.ERROR, 'x').tags, 'danger')
