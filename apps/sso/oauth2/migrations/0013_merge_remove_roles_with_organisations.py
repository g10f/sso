from django.db import migrations


class Migration(migrations.Migration):
    """joins the two migrations 0010, which were made in different branches"""

    dependencies = [
        ('oauth2', '0010_remove_roles_with_organisations'),
        ('oauth2', '0012_keycloak_session_id'),
    ]

    operations = []
