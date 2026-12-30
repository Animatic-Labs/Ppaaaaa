from . import subscriptions
from . import mail, medals, moderation, notifications
from . import session_views
from .social import stickers
from django.urls import path
from django.views.generic import TemplateView
from . import views, frame_uploads, daily_views, trump_views
from django.conf import settings
from django.conf.urls import include

from . import studios, identity, studio_mail

urlpatterns = [
    path("studios/<int:pk>/unblock/", identity.unblock,
         name="studio_unblock"),
    path("studios/<int:pk>/appearance/", identity.appearance,
         name="studio_appearance"),
    path("studios/switch/", identity.switch, name="studio_switch"),
    path("studio/<slug:handle>/", identity.profile, name="studio_profile"),
    path("studios/", studios.page, name="studios"),
    path("studios/<int:pk>/", studios.page, name="studio"),
    path("mail/studio-image/<int:pk>/", studio_mail.picture,
         name="studio_picture"),
    path("mail/", mail.mailbox, name="mail"),
    path("mail/find/", mail.find, name="mail_find"),
    path("mail/image/<str:pk>/", mail.picture, name="mail_picture"),
    path("contact/", mail.contact, name="contact"),
    path("settings/security/sessions/<uuid:pk>/revoke/",
         session_views.revoke, name="revoke_session"),
    path("settings/security/sessions/revoke-others/",
         session_views.revoke_others, name="revoke_others"),
    path("subscription/<int:pk>/", subscriptions.change,
         name="subscription"),
    path("notifications/", notifications.inbox, name="notifications"),
    path("moderation/user/<int:user_id>/", moderation.mute, name="mute"),
    path("moderation/comment/<int:comment_id>/", moderation.mute,
         name="mute_comment"),
    path("cartoon/<int:pk>/medals/", medals.give, name="give_medal"),
    path("cartoon/<int:pk>/medals/<int:medal_id>/", medals.redeem,
         name="redeem_medal"),
    path(
        "terms/",
        TemplateView.as_view(template_name="cartoons/terms.html"),
        name="terms",
    ),
    path("stickers/", stickers, name="stickers"),
    path('', views.index, name='index'),
    path("donation/dismiss/", views.dismiss_donation, name="dismiss_donation"),
    path("feed/", views.feed, name="feed"),
    path('search/', views.search, name='search'),
    path("trump/", trump_views.place, name="trump_place"),
    path("trump/<int:pk>/remove/", trump_views.remove, name="trump_remove"),
    path("daily/", daily_views.archive, name="daily_archive"),
    path("daily/propose/", daily_views.propose, name="daily_propose"),
    path("daily/pool/", daily_views.pool, name="daily_pool"),
    path("daily/<int:pk>/", daily_views.detail, name="daily_detail"),
    path("daily/<int:pk>/boost/", daily_views.boost, name="daily_boost"),
    path("daily/<int:pk>/review/", daily_views.review, name="daily_review"),
    path("daily/entry/<int:pk>/exclude/", daily_views.exclude,
         name="daily_exclude"),
    path("cartoon/<int:pk>/daily/", daily_views.submit, name="daily_submit"),
    path('contest/<slug:slug>/', views.contest, name='contest'),
    path('contest/<slug:slug>/theme/', views.update_contest_theme,
         name='update_contest_theme'),
    path('contest/<slug:slug>/comments/', views.get_page_comments,
         name='get_page_comments'),
    path('contest/<slug:slug>/comments/add/', views.add_page_comment,
         name='add_page_comment'),
    path('search/set-tag-mode/', views.set_search_tag_mode,
         name='set_search_tag_mode'),
    path("editor/upload/", frame_uploads.stage, name="editor_upload"),
    path('new/', views.editor, name='editor_create'),
    path('edit/<int:pk>/', views.editor, name='editor_edit'),
    path("cartoon/<int:pk>/frames/", views.cartoon_frame,
         name="cartoon_frame"),
    path('cartoon/<int:pk>/', views.detail, name='detail'),
    path('cartoon/<int:pk>/download/', views.download_cartoon,
         name='download_cartoon'),
    path(
        'cartoon/<int:pk>/delete/',
        views.delete_cartoon,
        name='delete_cartoon'),
    path(
        'cartoon/<int:pk>/delete-own/',
        views.delete_own_cartoon,
        name='delete_own_cartoon'),
    path('cartoon/<int:pk>/like/', views.toggle_cartoon_like,
         name='toggle_cartoon_like'),
    path(
        'cartoon/<int:pk>/mark-comments-seen/',
        views.mark_comments_seen,
        name='mark_comments_seen'),
    path(
        'cartoon/<int:pk>/comments/',
        views.get_comments,
        name='get_comments'),
    path('cartoon/<int:pk>/comments/add/', views.add_comment,
         name='add_comment'),
    path(
        'comment/<int:comment_pk>/edit/',
        views.edit_comment,
        name='edit_comment'),
    path(
        'comment/<int:comment_pk>/delete/',
        views.delete_comment,
        name='delete_comment'),
    path(
        'comment/<int:comment_pk>/delete-own/',
        views.delete_own_comment,
        name='delete_own_comment'),
    path(
        'comment/<int:comment_pk>/descendants-count/',
        views.get_comment_descendants_count,
        name='get_comment_descendants_count'),
    path(
        'comment/<int:comment_pk>/pin/',
        views.pin_comment,
        name='pin_comment'),
    path('comment/<int:comment_pk>/like/', views.toggle_comment_like,
         name='toggle_comment_like'),
    path('comment/<int:comment_pk>/replies/',
         views.get_replies, name='get_replies'),
    path('comment/<int:comment_pk>/thread/',
         views.get_thread, name='get_thread'),
    path('set-comment-sort/', views.set_comment_sort, name='set_comment_sort'),
    path('register/', views.register, name='register'),
    path('privacy-policy/', views.privacy_policy, name='privacy_policy'),
    path('user/<str:username>/', views.user_profile, name='user_profile'),
    path('user/<str:username>/comments/', views.get_user_profile_comments,
         name='user_profile_comments'),
    path(
        'user/<str:username>/note/',
        views.save_user_note,
        name='save_user_note'),
    path(
        'user/<str:username>/block/',
        views.toggle_block_user,
        name='toggle_block_user'),
    path("cartoon/<int:pk>/album/", views.set_album, name="set_album"),
    path(
        'cartoon/<int:pk>/pin/',
        views.toggle_cartoon_pin,
        name='toggle_cartoon_pin'),
    path('settings/', views.account_settings, name='account_settings'),
    path('settings/appearance/', views.update_appearance,
         name='update_appearance'),
    path('user/<str:username>/appearance-access/', views.manage_appearance,
         name='manage_appearance'),
    path(
        'settings/password/',
        views.change_password,
        name='change_password'),
    path(
        'settings/username/',
        views.update_username,
        name='update_username'),
    path(
        'settings/display-name/',
        views.update_display_name,
        name='update_display_name'),
    path(
        'settings/description/',
        views.update_description,
        name='update_description'),
    path(
        'settings/blocklist/add/',
        views.blocklist_add,
        name='blocklist_add'),
    path(
        'cartoon/<int:pk>/recommendations/',
        views.get_recommendations,
        name='get_recommendations'),
    path(
        'cartoon/<int:pk>/continuations/',
        views.get_continuations,
        name='get_continuations'),
    path(
        'cartoon/<int:pk>/favorite/',
        views.toggle_favorite,
        name='toggle_favorite'),
    path(
        'cartoon/<int:pk>/set-as-avatar/',
        views.set_as_avatar,
        name='set_as_avatar'),
    path(
        'my-avatar-cartoons/',
        views.get_avatar_cartoons,
        name='get_avatar_cartoons'),
    path('delete-avatar/', views.delete_avatar, name='delete_avatar'),
    path('verify/<uuid:token>/', views.verify_email, name='verify_email'),
    path(
        'verification-sent/',
        views.verification_sent,
        name='verification_sent'
    ),
    path(
        'resend-verification/',
        views.resend_verification,
        name='resend_verification'
    ),
]

if settings.DEBUG:
    import debug_toolbar
    urlpatterns += [
        path('__debug__/', include(debug_toolbar.urls)),
    ]
