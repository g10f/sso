from django.conf import settings
from ipware import get_client_ip as ipware_get_client_ip


def get_client_ip(request):
    """
    The IP address of the client, or None if it can't be determined.

    ipware only returns an address if the length of X-Forwarded-For matches SSO_THROTTLE_PROXY_COUNT. A client that
    sends its own X-Forwarded-For makes the header longer. The address of the direct peer (normally the last proxy) is
    used then, because a client can't choose that one.
    """
    client_ip, _ = ipware_get_client_ip(request, proxy_count=settings.SSO_THROTTLE_PROXY_COUNT)
    return client_ip or request.META.get('REMOTE_ADDR') or None
