from django.conf import settings
from django.db import models


class EndedSession(models.Model):
    """
    A session of Keycloak that has ended before its time. The sessions of the SSO are only in the cookies, so the cookies of
    this one have to be rejected. Deleted by cleartokens as soon as the cookies and tokens have expired anyway.
    """
    session_id = models.CharField(max_length=255, unique=True)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.CASCADE, related_name='+')
    # Ended at Keycloak: the refresh tokens that clients got in this session are no longer valid either. Not after a logout at the
    # SSO, there the clients stay logged in.
    revokes_tokens = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    def __str__(self):
        return self.session_id
