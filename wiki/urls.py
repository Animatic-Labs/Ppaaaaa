from django.urls import path

from . import views

app_name = "wiki"
urlpatterns = [
    path("wiki", views.article, name="index"),
    path("wiki/", views.article),
    path(
        "wiki/special/create",
        views.article,
        {"action": "create"},
        name="create",
    ),
    path("wiki/special/files/<int:pk>", views.image, name="image"),
    path("wiki/special/upload", views.upload, name="upload"),
    path("wiki/special/cards", views.cards, name="cards"),
    path("wiki/special/users", views.users, name="users"),
    path("wiki/special/comments/<int:pk>", views.comments, name="comments"),
    path(
        "wiki/special/comments/<int:pk>/add", views.add_comment, name="add"
    ),
    path("wiki/special/<str:kind>", views.listing, name="list"),
]
for prefix in ("wiki/", "wiki/<str:title>/"):
    for action in (
        "edit",
        "history",
        "pending",
        "revision",
        "diff",
        "manage",
    ):
        urlpatterns.append(
            path(prefix + action, views.article, {"action": action})
        )
        if action in ("revision", "diff", "edit"):
            urlpatterns.append(
                path(
                    prefix + action + "/<str:number>",
                    views.article,
                    {"action": action},
                )
            )
    urlpatterns.append(
        path(
            prefix + "diff/<str:number>/<str:other>",
            views.article,
            {"action": "diff"},
        )
    )
urlpatterns.append(path("wiki/<str:title>", views.article))
