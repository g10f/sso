from django.db import migrations, models


def change_to_list(apps, schema_editor):
    """
    The roles type "list-with-organisation" is removed. Its clients expect a list, so they get the roles as a
    list without the organisation. Without this change they would get the default, a space delimited string.
    """
    Client = apps.get_model('oauth2', 'Client')
    Client.objects.filter(roles_type='list-with-organisation').update(roles_type='list')


class Migration(migrations.Migration):

    dependencies = [
        ('oauth2', '0009_devicecode'),
    ]

    operations = [
        # going back changes nothing: "list" is valid there too, and which clients had the other type is not known
        migrations.RunPython(change_to_list, migrations.RunPython.noop),
        migrations.AlterField(
            model_name='client',
            name='roles_type',
            field=models.CharField(blank=True, choices=[('list', 'List')],
                                   help_text='Type of the roles claim in the id_token and access token. Can be a space delimited string (default) or a list.',
                                   max_length=255, verbose_name='Roles type'),
        ),
    ]
