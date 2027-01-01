from django.conf import settings
from django.db import models
from django.urls import reverse


class Page(models.Model):
    title = models.CharField(max_length=100)
    home = models.BooleanField(default=False)
    deleted = models.BooleanField(default=False)
    serial = models.PositiveIntegerField(default=0)
    live = models.ForeignKey(
        "Revision", null=True, on_delete=models.PROTECT, related_name="+"
    )

    def url(self, action="", number=""):
        path = "" if self.home else self.title.replace(" ", "_")
        return reverse("wiki:index") + "".join(
            "/" + part for part in (path, action, str(number)) if part
        )

    @property
    def topic(self):
        return f"wiki:{self.pk}"


class Name(models.Model):
    key = models.CharField(max_length=220, unique=True)
    page = models.ForeignKey(Page, on_delete=models.CASCADE)


class Revision(models.Model):
    page = models.ForeignKey(
        Page, on_delete=models.CASCADE, related_name="editions"
    )
    major = models.PositiveIntegerField()
    minor = models.PositiveIntegerField()
    text = models.TextField()
    summary = models.CharField(max_length=220, blank=True)
    created = models.DateTimeField(auto_now_add=True, db_index=True)
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL
    )
    parent = models.ForeignKey(
        "self", null=True, on_delete=models.PROTECT, related_name="+"
    )
    base = models.ForeignKey(
        "self", null=True, on_delete=models.PROTECT, related_name="+"
    )
    state = models.CharField(
        max_length=16,
        db_index=True,
        choices=[
            ("public", "Опубликована"),
            ("pending", "На проверке"),
            ("approved", "Принята"),
            ("rejected", "Отклонена"),
            ("stale", "Устарела"),
        ],
    )
    hidden = models.BooleanField(default=False)
    reason = models.CharField(max_length=300, blank=True)
    reviewer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    reviewed = models.DateTimeField(null=True)
    notified = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["page", "major", "minor"], name="wiki_number"
            )
        ]

    def __str__(self):
        return f"{self.major}.{self.minor}"

    @property
    def url(self):
        return self.page.url("revision", self)


class Bookmark(models.Model):
    page = models.ForeignKey(Page, on_delete=models.CASCADE)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE
    )
    favorite = models.BooleanField(default=False)
    seen = models.ForeignKey(Revision, null=True, on_delete=models.SET_NULL)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "page"], name="wiki_bookmark"
            )
        ]


class Picture(models.Model):
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL
    )
    created = models.DateTimeField(auto_now_add=True)
    data = models.BinaryField()
    revisions = models.ManyToManyField(Revision, related_name="pictures")


class Event(models.Model):
    page = models.ForeignKey(Page, on_delete=models.CASCADE)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL
    )
    detail = models.CharField(max_length=300)
    created = models.DateTimeField(auto_now_add=True)
