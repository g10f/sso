from django.urls import path

from sso.auth.views import LoginView, TokenView, logout
from sso.auth.views.profile import DetailView, AddTOTP, AddU2FView, DeviceUpdateView
from sso.keycloak.account import login_page, managed_by_keycloak, security_page

app_name = 'auth'

urlpatterns = [
    path('login/', LoginView.as_view(), name='login'),
    path('logout/', logout, name='logout'),
    path('token/<int:device_id>/<str:user_data>/', managed_by_keycloak(login_page)(TokenView.as_view()), name='token'),
    path('mfa/', managed_by_keycloak(security_page)(DetailView.as_view()), name='mfa-detail'),
    path('mfa/<int:pk>/', managed_by_keycloak(security_page)(DeviceUpdateView.as_view()), name='mfa-update'),
    path('totp/new/', managed_by_keycloak(security_page)(AddTOTP.as_view()), name='totp_add_device'),
    path('u2f/new/', managed_by_keycloak(security_page)(AddU2FView.as_view()), name='u2f_add_device'),
]
