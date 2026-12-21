from django import forms
from django.contrib.gis import forms as gis_forms
from django.forms import widgets
from django.forms.widgets import FILE_INPUT_CONTRADICTION
from django.utils.html import format_html
from django.utils.translation import gettext_lazy as _
from django_recaptcha.widgets import ReCaptchaV2Checkbox


def add_class_to_css_class(classes, new_classes):
    """
    Return the class string `classes` with the classes of `new_classes` (one or more, separated by blanks) added,
    each only once and in their order.
    """
    result = classes.split()
    for new_class in new_classes.split():
        if new_class not in result:
            result.append(new_class)
    return " ".join(result)


def add_class_to_attr(attrs, new_class):
    new_attrs = attrs.copy() if attrs else {}
    new_attrs['class'] = add_class_to_css_class(new_attrs.get('class', ''), new_class)
    return new_attrs


class Widget(forms.Widget):
    def __init__(self, attrs=None, **kwargs):
        # add form-control class
        new_attrs = add_class_to_attr(attrs, 'form-control')
        super().__init__(new_attrs, **kwargs)


class ReadOnlyWidget(forms.Widget):
    template_name = 'bootstrap/forms/widgets/read_only.html'

    def __init__(self, attrs=None, **kwargs):
        # add form-control class
        new_attrs = add_class_to_attr(attrs, 'form-control-plaintext')
        super().__init__(new_attrs, **kwargs)


class YesNoWidget(ReadOnlyWidget):
    template_name = 'bootstrap/forms/widgets/yes_no.html'


class ReadOnlyField(forms.Field):
    widget = ReadOnlyWidget

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("required", False)
        super().__init__(*args, **kwargs)

    def bound_data(self, data, initial):
        # Always return initial because the widget doesn't
        # render an input field.
        return initial

    def has_changed(self, initial, data):
        return False


class ReadOnlyYesNoField(ReadOnlyField):
    widget = YesNoWidget


class ImageWidget(forms.ClearableFileInput):
    """
    An ImageField Widget a thumbnailed image as well as a link to the current one if it has one.
    """
    template_name = 'bootstrap/forms/widgets/clearable_file_input.html'

    def __init__(self, attrs=None, **kwargs):
        # add form-control class
        new_attrs = add_class_to_attr(attrs, 'form-control')
        super().__init__(new_attrs, **kwargs)


class CheckInputMixin:
    # form-check-input is set in the attrs and not in the template, so that the class attribute exists only once and
    # BootstrapBoundField can add is-invalid to it. The attrs are passed on to every option of a multiple choice.
    def __init__(self, attrs=None, *args, **kwargs):
        super().__init__(add_class_to_attr(attrs, 'form-check-input'), *args, **kwargs)


class RadioSelect(CheckInputMixin, forms.widgets.RadioSelect):
    template_name = 'bootstrap/forms/widgets/checkbox_select_multiple.html'
    option_template_name = 'django/forms/widgets/checkbox_option.html'


class CheckboxSelectMultiple(CheckInputMixin, forms.widgets.CheckboxSelectMultiple):
    template_name = 'bootstrap/forms/widgets/checkbox_select_multiple.html'


class HiddenInput(Widget, forms.HiddenInput):
    """
    Hidden field, can be used as honey pot for bots.
    The field is hidden with a css class and not with type="hidden"
    """
    pass


class TextInput(Widget, forms.TextInput):
    pass


class URLInput(Widget, forms.URLInput):
    pass


class EmailInput(Widget, forms.EmailInput):
    pass


class PasswordInput(Widget, forms.PasswordInput):
    pass


class Textarea(Widget, forms.Textarea):
    pass


class Select(forms.Select):
    def __init__(self, attrs=None, **kwargs):
        # add form-control class
        new_attrs = add_class_to_attr(attrs, 'form-select')
        super().__init__(new_attrs, **kwargs)


class Select2(forms.Select):
    class Media:
        css = {
            'all': ('css/select2.min.css',)
        }
        js = ('js/vendor/select2.min.js',)

    def __init__(self, attrs=None, **kwargs):
        # add select2 class
        new_attrs = add_class_to_attr(attrs, 'select2 form-select w-100')
        super().__init__(new_attrs, **kwargs)


class Select2Multiple(forms.SelectMultiple):
    class Media:
        css = {
            'all': ('css/select2.min.css',)
        }
        js = ('js/vendor/select2.min.js',)

    def __init__(self, attrs=None, **kwargs):
        if attrs is None:
            attrs = {}
        attrs['multiple'] = True
        # add select2 class
        new_attrs = add_class_to_attr(attrs, 'select2 form-select w-100')
        super().__init__(new_attrs, **kwargs)


class SelectMultiple(forms.SelectMultiple):
    def __init__(self, attrs=None, **kwargs):
        # add form-control class
        new_attrs = add_class_to_attr(attrs, 'form-select')
        super().__init__(new_attrs, **kwargs)


class SelectMultipleWithCurrently(SelectMultiple):
    def __init__(self, attrs=None, currently=None):
        super().__init__(attrs)
        self.currently = currently

    def render(self, name, value, attrs=None, renderer=None):
        html = super().render(name, value, attrs, renderer)
        if self.currently is not None:
            html = format_html(
                '<p class="form-control-static">{} {}</p>{}',
                _('Currently:'), self.currently,
                html
            )
        return html


class CheckboxInput(CheckInputMixin, forms.CheckboxInput):
    # overridden 'django/forms/widgets/checkbox.html' template
    template_name = 'bootstrap/forms/widgets/checkbox.html'


class SelectDateWidget(widgets.SelectDateWidget):
    template_name = 'bootstrap/forms/widgets/select_date.html'

    def __init__(self, attrs=None, years=None, months=None, empty_label=None):
        a = attrs.copy() if attrs else {}
        # add bootstrap form-control css class
        css_classes = a.get('class', '').split()
        css_classes.append('form-select')
        a['class'] = ' '.join(css_classes)
        super().__init__(attrs=a, years=years, months=months, empty_label=empty_label)


class OSMWidget(gis_forms.OSMWidget):
    template_name = "gis/openlayers-osm-ex.html"
    class Media:
        js = (
            'js/gis/OLMapWidgetExt.js',
        )


class FilteredSelectMultiple(forms.SelectMultiple):
    """
    A SelectMultiple with a JavaScript filter interface.

    Note that the resulting JavaScript assumes that the jsi18n
    catalog has been loaded in the page
    copy from django admin
    """

    @property
    def media(self):
        js = (
            'vendor/core.js',
            'vendor/SelectBox.js',
            'vendor/SelectFilter2.js',
            'formsets.js'
        )
        return forms.Media(js=["js/%s" % path for path in js])

    def __init__(self, verbose_name, attrs=None, choices=()):
        new_attrs = add_class_to_attr(attrs, 'selectfilter')
        new_attrs['data-field-name'] = verbose_name
        super().__init__(new_attrs, choices)

    def get_context(self, name, value, attrs):
        context = super().get_context(name, value, attrs)
        return context


class Base64ImageWidget(widgets.Input):
    input_type = 'text'
    template_name = 'bootstrap/forms/widgets/base64_image.html'

    class Media:
        css = {
            'all': ('vendor/cropper.min.css',)
        }
        js = (
            'vendor/cropper.min.js',
            'js/base64_image.js',
        )

    def modal_id(self, name):
        return name + '_modal_id'

    def get_context(self, name, value, attrs):
        context = super().get_context(name, value, attrs)
        modal_id = self.modal_id(name)
        context['widget'].update({
            'modal_id': modal_id}
        )
        return context


class ClearableBase64ImageWidget(Base64ImageWidget):
    clear_checkbox_label = _('Clear')
    initial_text = _('Currently')
    input_text = _('Change')

    def clear_checkbox_name(self, name):
        """
        Given the name of the file input, return the name of the clear checkbox
        input.
        """
        return name + '-clear'

    def clear_checkbox_id(self, name):
        """
        Given the name of the clear checkbox input, return the HTML id for it.
        """
        return name + '_id'

    def is_initial(self, value):
        """
        Return whether value is considered to be initial value.
        """
        return bool(value and getattr(value, 'url', False))

    def get_context(self, name, value, attrs):
        context = super().get_context(name, value, attrs)
        checkbox_name = self.clear_checkbox_name(name)
        checkbox_id = self.clear_checkbox_id(checkbox_name)
        context['widget'].update({
            'checkbox_name': checkbox_name,
            'checkbox_id': checkbox_id,
            'is_initial': self.is_initial(value),
            'input_text': self.input_text,
            'initial_text': self.initial_text,
            'clear_checkbox_label': self.clear_checkbox_label,
        })
        return context

    def value_from_datadict(self, data, files, name):
        upload = super().value_from_datadict(data, files, name)
        if not self.is_required and CheckboxInput().value_from_datadict(
            data, files, self.clear_checkbox_name(name)):

            if upload:
                # If the user contradicts themselves (uploads a new file AND
                # checks the "clear" checkbox), we return a unique marker
                # object that FileField will turn into a ValidationError.
                return FILE_INPUT_CONTRADICTION
            # False signals to clear any existing value, as opposed to just None
            return False
        return upload

    def value_omitted_from_data(self, data, files, name):
        return (
            super().value_omitted_from_data(data, files, name) and
            self.clear_checkbox_name(name) not in data
        )

class ReCaptchaV2VisibleCheckbox(ReCaptchaV2Checkbox):
    # since version 4.1 ReCaptchaV2Checkbox has input_type = "hidden"
    # https://github.com/django-recaptcha/django-recaptcha/commit/63c39c7b10a444506930bfaaefcafa28084f8587
    input_type = None
