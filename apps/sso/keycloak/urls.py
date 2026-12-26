from django.urls import path

from sso.keycloak import views

app_name = 'keycloak'

urlpatterns = [
    path('login/', views.login, name='login'),
    path('callback/', views.callback, name='callback'),
    path('frontchannel-logout/', views.frontchannel_logout, name='frontchannel-logout'),
]
