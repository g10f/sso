from django.forms.boundfield import BoundField
from django.forms.renderers import TemplatesSetting

from .bootstrap import add_class_to_css_class


class BootstrapBoundField(BoundField):
    """
    Marks the widget of a field with errors with Bootstrap's is-invalid class, so the field is drawn red and a
    following .invalid-feedback is shown. The class is added to the classes of the widget (form-control, form-select,
    ...): the attrs built here replace those of the widget, they are not merged by Django.
    """

    def build_widget_attrs(self, attrs, widget=None):
        attrs = super().build_widget_attrs(attrs, widget)
        widget = widget or self.field.widget
        if self.errors and not widget.is_hidden:
            classes = add_class_to_css_class(widget.attrs.get('class', ''), attrs.get('class', ''))
            attrs['class'] = add_class_to_css_class(classes, 'is-invalid')
        return attrs


class BootstrapFormRenderer(TemplatesSetting):
    # Django 5.2: the BoundField class of all forms rendered with this renderer (settings.FORM_RENDERER)
    bound_field_class = BootstrapBoundField
