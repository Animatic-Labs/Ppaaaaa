from django.db import models, router, transaction
import base64
import binascii
import re
from django.contrib.auth.models import User
from django.core.validators import MaxValueValidator
from django.core.serializers.json import DjangoJSONEncoder
import uuid
from django.utils import timezone
from datetime import timedelta


class UnicodeJSONEncoder(DjangoJSONEncoder):
    """Как обычный DjangoJSONEncoder, но не экранирует не-ASCII
    символы в \\uXXXX - иначе кириллица в JSON-полях (например,
    Cartoon.tags) хранится нечитаемыми escape-последовательностями и
    её невозможно найти обычным LIKE/icontains по сырому тексту поля
    (см. поиск - views.search())."""
    def __init__(self, *args, **kwargs):
        kwargs['ensure_ascii'] = False
        super().__init__(*args, **kwargs)


BACKGROUND_WHITE = '#ffffff'
BACKGROUND_BLACK = '#000000'


def normalize_background(value):
    if isinstance(value, str) and re.fullmatch(r"#[0-9a-f]{6}", value):
        return value
    return BACKGROUND_WHITE


def normalize_frame_backgrounds(raw, frames_count):
    """Список фонов ровно на frames_count кадров: неизвестные значения
    и недостающие хвостовые кадры - белые (так рисовались все мульты до
    появления фонов), лишние значения отбрасываются."""
    raw = raw if isinstance(raw, list) else []
    result = [normalize_background(c)
              for c in raw[:frames_count]]
    result += [BACKGROUND_WHITE] * (frames_count - len(result))
    return result


class Mute(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE)
    moderator = models.ForeignKey(
        User, null=True, on_delete=models.SET_NULL, related_name="+",
    )
    reason = models.CharField(max_length=32)
    issued_at = models.DateTimeField(auto_now=True)
    expires_at = models.DateTimeField(null=True)

    @classmethod
    def active(cls):
        return cls.objects.filter(
            models.Q(expires_at=None) | models.Q(expires_at__gt=timezone.now())
        )


class CartoonQuerySet(models.QuerySet):
    def visible(self):
        return self.exclude(author_id__in=Mute.active().values("user_id"))

    def discoverable(self):
        return self.visible().filter(in_album=True, is_draft=False)

    def continuable_by(self, user):
        if user.is_authenticated:
            return self.filter(
                models.Q(is_draft=False) | models.Q(author=user),
            )
        return self.filter(is_draft=False)


class Cartoon(models.Model):
    studio = models.ForeignKey(
        "Studio", null=True, blank=True, on_delete=models.PROTECT,
    )
    is_draft = models.BooleanField(default=False, verbose_name="Черновик")
    in_album = models.BooleanField(default=True, verbose_name="В альбоме")
    objects = CartoonQuerySet.as_manager()

    title = models.CharField(max_length=100, verbose_name="Название")
    author = models.ForeignKey(User, on_delete=models.SET_NULL, null=True,
                               blank=True, related_name='cartoons')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    preview = models.ImageField(upload_to='cartoons/gifs/')
    frame_count = models.PositiveIntegerField(default=0, editable=False)
    # метаданные кадров
    fps = models.PositiveSmallIntegerField(default=12)
    description = models.TextField(
        max_length=1000, blank=True, verbose_name="Описание")
    tags = models.JSONField(
        default=list, blank=True, encoder=UnicodeJSONEncoder,
        verbose_name="Теги")
    views_count = models.PositiveIntegerField(
        default=0, verbose_name="Просмотры")
    author_last_seen_comments = models.DateTimeField(null=True, blank=True)
    is_pinned = models.BooleanField(
        default=False, verbose_name="Закреплён на странице автора")
    # Оригинал для этого мульта - если он сам является продолжением.
    # SET_NULL, а не CASCADE: удаление оригинала не должно утаскивать
    # за собой все продолжения.
    continuation_of = models.ForeignKey(
        'self', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='continuations', verbose_name="Оригинал")
    # Фон каждого кадра (#rrggbb), параллельно frames_data.
    # Кадры прозрачные - фон подкладывается под них при сборке GIF, в
    # плеере и в редакторе. Пустой список у старых мультов = все белые;
    # читать через frame_backgrounds_full().
    sound_paid = models.BooleanField(default=False)
    sound = models.JSONField(null=True, blank=True)
    layers = models.JSONField(null=True, blank=True)
    frame_backgrounds = models.JSONField(
        default=list, blank=True, verbose_name="Фоны кадров")

    class Meta:
        ordering = ['-created_at']  # сортировка по новизне

    def __str__(self):
        return self.title

    def frame_backgrounds_full(self):
        count = (
            len(self._pending_frames)
            if hasattr(self, "_pending_frames") else self.frame_count
        )
        return normalize_frame_backgrounds(self.frame_backgrounds, count)

    @property
    def frames_data(self):
        """Полная последовательность для редактора и экспорта."""
        if hasattr(self, "_pending_frames"):
            return self._pending_frames
        if not self.pk or not self.frame_count:
            return []
        rows = self.frame_rows.order_by("position")
        return [row.data_url() for row in rows.iterator(chunk_size=8)]

    @frames_data.setter
    def frames_data(self, value):
        self._pending_frames = value

    def save(self, *args, **kwargs):
        fields = kwargs.get("update_fields")
        if not hasattr(self, "_pending_frames") or (
            fields is not None and "frames_data" not in fields
        ):
            return super().save(*args, **kwargs)
        frames = self._pending_frames
        if not isinstance(frames, list):
            raise ValueError("Expected a list of frames")
        db = kwargs.get("using") or router.db_for_write(
            type(self), instance=self,
        )
        if fields is not None:
            kwargs["update_fields"] = (set(fields) - {"frames_data"}) | {
                "frame_count", "updated_at",
            }
        with transaction.atomic(using=db):
            self.frame_count = len(frames)
            super().save(*args, **kwargs)
            CartoonFrame.replace(db, self.pk, frames)
        del self._pending_frames


class SoundFile(models.Model):
    cartoon = models.ForeignKey(
        Cartoon, on_delete=models.CASCADE, related_name="audio_files",
    )
    position = models.PositiveSmallIntegerField()
    data = models.BinaryField()

    class Meta:
        ordering = ["position"]
        constraints = [
            models.UniqueConstraint(
                fields=["cartoon", "position"], name="unique_sound_position",
            ),
        ]


class CartoonFrame(models.Model):
    cartoon = models.ForeignKey(
        Cartoon, related_name="frame_rows", on_delete=models.CASCADE,
    )
    position = models.PositiveIntegerField()
    png = models.BinaryField()
    # Cached lossless WebP for the public lossless=1 frame endpoint.
    # None means not computed yet; b"" means PNG is already smaller.
    webp = models.BinaryField(null=True, editable=False)
    legacy = models.JSONField(null=True, editable=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["cartoon", "position"],
                name="unique_cartoon_frame",
            )
        ]

    @classmethod
    def replace(cls, db, pk, frames):
        """Keep matching PNG rows inside the parent save transaction."""
        rows = cls.objects.using(db).filter(cartoon_id=pk)
        spare = {}
        kept, obsolete = set(), set()
        for row in rows.iterator(chunk_size=8):
            value = row.data_url()
            if row.position < len(frames) and frames[row.position] == value:
                kept.add(row.position)
            else:
                obsolete.add(row.pk)
                if isinstance(value, str):
                    spare.setdefault(value, []).append(row.pk)

        moves, inserts = {}, []
        for pos, value in enumerate(frames):
            if pos in kept:
                continue
            candidates = spare.get(value) if isinstance(value, str) else None
            if candidates:
                moves[candidates.pop()] = pos
            else:
                inserts.append(pos)
        if moves:
            # Temporarily move out of the occupied range before a permutation.
            keys = list(moves)
            for start in range(0, len(keys), 400):
                rows.filter(pk__in=keys[start:start+400]).update(
                    position=models.F("position") + 5000,
                )
        discarded = list(obsolete.difference(moves))
        for start in range(0, len(discarded), 400):
            rows.filter(pk__in=discarded[start:start+400]).delete()
        for row_id, pos in moves.items():
            rows.filter(pk=row_id).update(position=pos)
        for start in range(0, len(inserts), 4):
            rows.bulk_create([
                cls.from_url(pk, i, frames[i]) for i in inserts[start:start+4]
            ])

    @classmethod
    def from_url(cls, pk, position, value):
        row = cls(cartoon_id=pk, position=position)
        prefix = "data:image/png;base64,"
        if isinstance(value, str) and value.startswith(prefix):
            try:
                row.png = base64.b64decode(value[len(prefix):], validate=True)
                if row.data_url() == value and row.png:
                    return row
            except (ValueError, binascii.Error):
                pass
        row.png = b""
        row.legacy = value
        return row

    def data_url(self):
        if not self.png:
            return self.legacy
        encoded = base64.b64encode(self.png).decode("ascii")
        return "data:image/png;base64," + encoded


class EmailVerificationToken(models.Model):
    user = models.OneToOneField(
        User,
        on_delete=models.CASCADE,
        related_name='verification_token'
        )
    token = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)  # новое поле
    expires_at = models.DateTimeField()

    def save(self, *args, **kwargs):
        if not self.expires_at:
            self.expires_at = timezone.now() + timedelta(hours=24)
        super().save(*args, **kwargs)

    def is_valid(self):
        return timezone.now() <= self.expires_at

    def __str__(self):
        return f"Token for {self.user.username}"


class CartoonLike(models.Model):
    cartoon = models.ForeignKey(Cartoon, on_delete=models.CASCADE,
                                related_name='likes')
    user = models.ForeignKey(User, on_delete=models.CASCADE,
                             null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['cartoon', 'user'],
                condition=models.Q(user__isnull=False),
                name='unique_cartoon_user_like'
            ),
        ]


class Comment(models.Model):
    studio = models.ForeignKey(
        "Studio", null=True, blank=True, on_delete=models.PROTECT,
    )
    # Комментарий относится либо к мульту (cartoon), либо к отдельной
    # странице сайта - сейчас это страницы конкурсов (page = имя конкурса,
    # см. views.contest). Ровно одно из двух заполнено.
    cartoon = models.ForeignKey(Cartoon, on_delete=models.CASCADE,
                                related_name='comments',
                                null=True, blank=True)
    page = models.CharField(max_length=50, blank=True, db_index=True)
    parent = models.ForeignKey('self', on_delete=models.CASCADE,
                               null=True, blank=True, related_name='replies')
    level = models.PositiveSmallIntegerField(default=0)
    author = models.ForeignKey(User, on_delete=models.SET_NULL,
                               null=True, blank=True)
    author_name = models.CharField(max_length=50, blank=True)
    text = models.TextField(max_length=2000)
    is_edited = models.BooleanField(default=False)
    is_pinned = models.BooleanField(default=False)
    is_deleted = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    likes_count = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(
                fields=['author', '-likes_count', '-created_at'],
                name='comment_author_popular_idx'),
            models.Index(
                fields=['cartoon', '-likes_count', '-created_at'],
                name='comment_cartoon_popular_idx'),
            models.Index(
                fields=['-created_at', '-id'],
                name='comment_recent_idx'),
        ]

    def __str__(self):
        if self.cartoon_id is None:
            return f"Комментарий на странице «{self.page}»"
        return f"Комментарий к «{self.cartoon}»"

    def display_author(self):
        if self.studio_id:
            return self.studio.name
        return self.personal_name()

    def personal_name(self):
        if self.author:
            pref = getattr(self.author, 'preference', None)
            if pref and pref.display_name:
                return pref.display_name
            return self.author.username
        return self.author_name or 'Аноним'


class CommentLike(models.Model):
    comment = models.ForeignKey(Comment, on_delete=models.CASCADE,
                                related_name='likes')
    user = models.ForeignKey(User, on_delete=models.CASCADE,
                             null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['comment', 'user'],
                condition=models.Q(user__isnull=False),
                name='unique_comment_user_like'
            ),
        ]


class ProfileBadge(models.Model):
    pumpkin_badge_allowed = models.BooleanField(default=False)
    fan_manual_until = models.DateField(null=True, blank=True)

    @property
    def fan_allowed(self):
        return bool(
            self.fan_manual_until
            and self.fan_manual_until >= timezone.localdate()
        )

    @property
    def has_fan_badge(self):
        return self.profile_badge == "fan" and self.fan_allowed

    profile_badge = models.CharField(
        max_length=10, default='none',
        choices=[('none', 'Без значка'), ('pumpkin', 'Тыква'),
                 ('fan', 'Фанат')])

    @property
    def has_pumpkin_badge(self):
        return self.pumpkin_badge_allowed and self.profile_badge == 'pumpkin'

    @property
    def badge_value(self):
        return "fan" if self.has_fan_badge else self.has_pumpkin_badge

    class Meta:
        abstract = True


class UserPreference(ProfileBadge):
    user = models.OneToOneField(User, on_delete=models.CASCADE,
                                related_name='preference')
    scary_theme_allowed = models.BooleanField(default=False)

    profile_theme = models.CharField(
        max_length=10, default='default',
        choices=[('default', 'По умолчанию'), ('scary', 'Страшная')])
    free_medal_day = models.DateField(null=True, blank=True)
    donation_dismissed_at = models.DateTimeField(null=True, editable=False)

    @property
    def donation_hidden(self):
        if self.fan_allowed:
            return True
        dismissed = self.donation_dismissed_at
        return dismissed is not None and timezone.now() < (
            dismissed + timedelta(days=30)
        )

    @property
    def effective_theme(self):
        return ('scary' if self.scary_theme_allowed
                and self.profile_theme == 'scary' else 'default')

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(profile_theme='default') | models.Q(
                    profile_theme='scary', scary_theme_allowed=True),
                name='allowed_profile_theme'),
            models.CheckConstraint(
                condition=models.Q(
                    profile_badge__in=["none", "fan"]) | models.Q(
                    profile_badge='pumpkin', pumpkin_badge_allowed=True),
                name='allowed_profile_badge'),
        ]

    comment_sort = models.CharField(
        max_length=10,
        default='popular',
        choices=[('popular', 'По популярности'), ('newest', 'По новизне')]
    )
    avatar = models.ForeignKey(
        'Cartoon', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='used_as_avatar'
    )
    avatar_gif = models.ImageField(upload_to='avatars/', null=True, blank=True)
    rec_sort = models.CharField(max_length=20, default='trending')
    rec_filter = models.CharField(
        max_length=20, default="no_anonymous",
        choices=[
            ("no_anonymous", "Кроме анонимных"),
            ("all", "Все мульты"),
            ("author", "Автор"),
        ],
    )
    index_sort = models.CharField(max_length=20, default='trending')
    # Отображаемое имя - показывается вместо C-key (User.username)
    # везде, где виден пользователь (комментарии, страница профиля и
    # т.д.). Не задано - показывается C-key. В отличие от C-key, не
    # ограничено требованиями к нику - только длиной.
    display_name = models.CharField(
        max_length=15, blank=True, default='', verbose_name="Отображаемое имя")
    description = models.TextField(
        max_length=1000, blank=True, default='', verbose_name="О себе")
    # Ставится только вручную в админке - не через какой-либо
    # пользовательский запрос.
    is_troll = models.BooleanField(
        default=False, verbose_name="Тролль",
        help_text="Комментарии показываются с кнопкой \"заблокировать\" "
                  "всем, а не только автору мульта.")
    # Режим комбинирования тегов-фильтров в поиске: И (нужны все теги)
    # или ИЛИ (достаточно любого). Переключается кнопкой в поисковой
    # строке, запоминается за авторизованным пользователем.
    search_tag_mode = models.CharField(
        max_length=3, default='and',
        choices=[('and', 'И'), ('or', 'ИЛИ')],
        verbose_name="Режим сочетания тегов в поиске")


class Subscription(models.Model):
    follower = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name="subscriptions",
    )
    author = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name="subscribers",
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["follower", "author"], name="unique_subscription",
            ),
            models.CheckConstraint(
                condition=~models.Q(author=models.F("follower")),
                name="no_self_subscription",
            ),
        ]


class UserBlock(models.Model):
    blocker = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name='blocked_users')
    blocked = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name='blocked_by_users')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = [('blocker', 'blocked')]


class UserNote(models.Model):
    author = models.ForeignKey(User, on_delete=models.CASCADE,
                               related_name='authored_notes')
    about = models.ForeignKey(User, on_delete=models.CASCADE,
                              related_name='notes_about')
    text = models.TextField(max_length=256, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = [('author', 'about')]


class CartoonView(models.Model):
    cartoon = models.ForeignKey(Cartoon, on_delete=models.CASCADE,
                                related_name='unique_views')
    user = models.ForeignKey(User, on_delete=models.CASCADE,
                             related_name='viewed_cartoons')

    class Meta:
        unique_together = [('cartoon', 'user')]


class ContestAppearance(models.Model):
    """Тема конкретного конкурса, заданная суперпользователем."""
    slug = models.SlugField(max_length=255, primary_key=True)
    theme = models.CharField(
        max_length=10, default='default',
        choices=[('default', 'По умолчанию'), ('scary', 'Страшная')])

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(theme__in=['default', 'scary']),
                name='valid_contest_theme'),
        ]


class SiteSettings(models.Model):
    """Синглтон (всегда pk=1) с общесайтовыми настройками, которые
    задаёт суперпользователь."""
    DEFAULT_DAILY_THEME_BASE_FUND = 2000

    default_avatar_gif = models.ImageField(
        upload_to='avatars/', null=True, blank=True,
        verbose_name="Аватар по умолчанию")
    daily_theme_base_fund = models.PositiveBigIntegerField(
        default=DEFAULT_DAILY_THEME_BASE_FUND,
        validators=[MaxValueValidator(10**12)],
        verbose_name="Базовый фонд темы дня (листики)",
        help_text="Для новых тем. Уже выбранные фонды не меняются.",
    )

    class Meta:
        verbose_name = "Настройки сайта"
        verbose_name_plural = "Настройки сайта"

    def __str__(self):
        return "Настройки сайта"

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)


class AccountAccessLog(models.Model):
    """Одна строка на пару (пользователь, IP), с которой он заходил
    на сайт - помогает админу увидеть все IP конкретного аккаунта и,
    наоборот, все аккаунты, заходившие с конкретного IP (мультиаккаунты,
    обход бана). device_id - id из cookie-файла (см. middleware.py),
    user_agent - строка браузера, обе сохраняются "как есть", без
    попытки собрать из них надёжный отпечаток устройства."""
    user = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name='access_logs')
    ip_address = models.GenericIPAddressField(verbose_name="IP-адрес")
    device_id = models.CharField(max_length=36, blank=True, default='')
    user_agent = models.CharField(max_length=255, blank=True, default='')
    first_seen = models.DateTimeField(auto_now_add=True)
    last_seen = models.DateTimeField(auto_now=True)
    visit_count = models.PositiveIntegerField(default=1)

    class Meta:
        unique_together = [('user', 'ip_address')]
        verbose_name = "Запись о входе"
        verbose_name_plural = "Записи о входах (IP/устройства)"

    def __str__(self):
        return f"{self.user.username} - {self.ip_address}"


class BannedIdentifier(models.Model):
    """IP-адрес или device_id (см. AccountAccessLog), забаненный
    вручную в админке - блокирует доступ к сайту с этого
    идентификатора (см. middleware.py), независимо от того, под
    каким аккаунтом или вообще без входа пытаются зайти."""
    KIND_IP = 'ip'
    KIND_DEVICE = 'device'
    KIND_CHOICES = [
        (KIND_IP, 'IP-адрес'),
        (KIND_DEVICE, 'Device ID (cookie)'),
    ]
    kind = models.CharField(max_length=10, choices=KIND_CHOICES)
    value = models.CharField(max_length=100, verbose_name="Значение")
    reason = models.CharField(
        max_length=255, blank=True, verbose_name="Причина")
    banned_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True)
    banned_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = [('kind', 'value')]
        verbose_name = "Бан по IP/устройству"
        verbose_name_plural = "Баны по IP/устройствам"

    def __str__(self):
        return f"{self.get_kind_display()}: {self.value}"


class Favorite(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE,
                             related_name='favorites')
    cartoon = models.ForeignKey(Cartoon, on_delete=models.CASCADE,
                                related_name='favorited_by')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = [('user', 'cartoon')]
        ordering = ['-created_at']


class RateLimitLock(models.Model):
    """До 256 строк для сериализации запросов без хранения IP."""
    slot = models.PositiveSmallIntegerField(primary_key=True)


class RateLimitEvent(models.Model):
    """Одно совершённое действие для ограничения частоты запросов (см.
    cartoons/ratelimit.py): key - "действие:кто" (аккаунт или IP).
    Хранится в базе, а не в кэше: на хостинге несколько процессов
    Django, у каждого был бы свой счётчик. Старые записи удаляются
    сами (ratelimit.py), их хватает на сутки."""
    key = models.CharField(max_length=150)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        indexes = [
            models.Index(fields=['key', 'created_at'],
                         name='ratelimit_key_time_idx'),
            models.Index(fields=['created_at'], name='ratelimit_time_idx'),
        ]


class FrameUpload(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner = models.CharField(max_length=100)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    total_bytes = models.PositiveBigIntegerField(default=0)


class UploadedPNG(models.Model):
    upload = models.ForeignKey(
        FrameUpload, related_name="parts", on_delete=models.CASCADE,
    )
    position = models.PositiveIntegerField()
    png = models.BinaryField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["upload", "position"],
                name="unique_upload_part",
            )
        ]


class DailyTheme(models.Model):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    SELECTED = "selected"
    STATES = [
        (PENDING, "На проверке"), (APPROVED, "В пуле"),
        (REJECTED, "Отклонена"), (SELECTED, "Выбрана"),
    ]

    title = models.CharField(max_length=180)
    proposer = models.ForeignKey(User, null=True, on_delete=models.SET_NULL)
    created = models.DateTimeField(auto_now_add=True)
    request_key = models.UUIDField(unique=True, default=uuid.uuid4)
    status = models.CharField(max_length=10, choices=STATES, default=PENDING)
    day = models.DateField(null=True, unique=True)
    fund = models.PositiveBigIntegerField(default=0)
    settled_at = models.DateTimeField(null=True)
    carried_out = models.BooleanField(default=False)

    def __str__(self):
        return self.title


class DailyThemeClock(models.Model):
    """Single row serializes selections, moderation and fund operations."""

    last_day = models.DateField(null=True)
    carry = models.PositiveBigIntegerField(default=0)


class DailyEntry(models.Model):
    theme = models.ForeignKey(
        DailyTheme, on_delete=models.PROTECT, related_name="entries",
    )
    cartoon = models.OneToOneField(
        Cartoon, null=True, on_delete=models.SET_NULL,
        related_name="daily_entry",
    )
    author = models.ForeignKey(User, null=True, on_delete=models.SET_NULL)
    submitted = models.DateTimeField(auto_now_add=True)
    excluded = models.BooleanField(default=False)
    votes = models.PositiveIntegerField(default=0)
    prize = models.PositiveBigIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["theme", "author"], name="daily_one_entry_per_author",
            ),
        ]


class LeafEntry(models.Model):
    studio = models.ForeignKey(
        "Studio", null=True, blank=True, on_delete=models.PROTECT,
    )
    actor_user = models.ForeignKey(
        User, null=True, on_delete=models.SET_NULL, related_name="+",
    )
    cartoon = models.ForeignKey(
        Cartoon, null=True, on_delete=models.SET_NULL, related_name="+",
    )
    daily_theme = models.ForeignKey(
        DailyTheme, null=True, on_delete=models.PROTECT, related_name="ledger",
    )
    created = models.DateTimeField(auto_now_add=True)
    owner = models.ForeignKey(User, null=True, on_delete=models.SET_NULL)
    amount = models.BigIntegerField()
    kind = models.CharField(max_length=24)
    actor = models.CharField(max_length=150, blank=True)
    recipient = models.CharField(max_length=150, blank=True)
    reason = models.CharField(max_length=200)
    key = models.CharField(max_length=100, unique=True, default=uuid.uuid4)

    @property
    def reward_title(self):
        if self.kind not in ("medal", "medal_reward"):
            return self.reason
        for prefix in ("Медаль за ", "За медаль: "):
            if self.reason.startswith(prefix):
                return self.reason[len(prefix):]
        return self.reason

    @property
    def sound_title(self):
        prefix = {"sound": "Озвучка ", "refund": "Возврат за "}.get(self.kind)
        if prefix and self.reason.startswith(prefix):
            return self.reason[len(prefix):]
        return ""

    @property
    def treasury_amount(self):
        return self.amount if self.kind == "issue" else -self.amount

    @property
    def treasury_reason(self):
        if self.kind == "medal" and self.amount == 0:
            return "Бесплатная выдача медали"
        if self.kind in ("issue", "award"):
            return self.reason
        return {
            "medal": "Выдача медали",
            "medal_reward": "Обмен медали на листики",
            "weekly": "Сутки в десятке недельных трендов",
            "share": "Награда за репост",
            "sound": "Оплата озвучки",
            "trump": "Оплата козырного места",
            "refund": "Возврат за озвучку",
            "buy": "Покупка листиков",
            "fan": "Начисление за подписку",
        }.get(self.kind, "Операция с листиками")


class LeafOrder(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    owner = models.ForeignKey(
        User, null=True, on_delete=models.SET_NULL)
    amount = models.PositiveIntegerField()
    payment = models.CharField(max_length=64, unique=True, null=True)
    state = models.CharField(max_length=20, default="new")
    created = models.DateTimeField(auto_now_add=True)


class TrumpBid(models.Model):
    single = models.BooleanField(default=False, editable=False)
    buyer = models.ForeignKey(User, null=True, on_delete=models.SET_NULL)
    cartoon = models.ForeignKey(
        Cartoon, null=True, on_delete=models.SET_NULL,
    )
    cartoon_title = models.CharField(max_length=100)
    amount = models.PositiveBigIntegerField()
    purchased_at = models.DateTimeField()
    expires_at = models.DateTimeField()
    previous = models.ForeignKey(
        "self", null=True, on_delete=models.PROTECT, related_name="+",
    )
    request_key = models.UUIDField(unique=True)
    payment = models.OneToOneField(LeafEntry, on_delete=models.PROTECT)
    removed_at = models.DateTimeField(null=True)
    removed_by = models.ForeignKey(
        User, null=True, on_delete=models.SET_NULL, related_name="+",
    )


class TrumpSlot(models.Model):
    """One row per promotion slot, 1 for all and 2 for single frames."""

    current = models.ForeignKey(
        TrumpBid, null=True, on_delete=models.PROTECT,
    )


class Medal(models.Model):
    studio = models.ForeignKey(
        "Studio", null=True, blank=True, on_delete=models.PROTECT,
    )
    cartoon = models.ForeignKey(
        Cartoon, on_delete=models.CASCADE, related_name="medals",
    )
    giver = models.ForeignKey(User, null=True, on_delete=models.SET_NULL)
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["cartoon", "giver"], name="unique_cartoon_medal",
            ),
        ]


class WeeklyClock(models.Model):
    checked = models.DateTimeField(default=timezone.now)
    starts = models.JSONField(default=dict)


class RemovedRankItem(models.Model):
    author_id = models.BigIntegerField(null=True)
    title = models.CharField(max_length=100, blank=True)
    cartoon_id = models.BigIntegerField()
    is_like = models.BooleanField()
    created = models.DateTimeField()
    removed = models.DateTimeField(default=timezone.now)


class Notification(models.Model):
    studio = models.ForeignKey(
        "Studio", null=True, on_delete=models.CASCADE, related_name="+",
    )
    studio_event = models.ForeignKey(
        "StudioPost", on_delete=models.CASCADE, null=True, related_name="+",
    )
    owner = models.ForeignKey(User, null=True, on_delete=models.CASCADE)
    actor = models.ForeignKey(
        User, null=True, on_delete=models.SET_NULL, related_name="+",
    )
    cartoon = models.ForeignKey(Cartoon, null=True, on_delete=models.CASCADE)
    comment = models.ForeignKey(Comment, null=True, on_delete=models.CASCADE)
    kind = models.CharField(max_length=10)
    message = models.TextField(blank=True)
    until = models.DateTimeField(null=True)
    created = models.DateTimeField(auto_now_add=True)
    read = models.BooleanField(default=False)

    class Meta:
        indexes = [models.Index(fields=["owner", "-id"])]


class SecondFactor(models.Model):
    user = models.OneToOneField("auth.User", on_delete=models.CASCADE)
    secret = models.TextField()
    recovery = models.JSONField(default=list)
    last_step = models.BigIntegerField()
    failures = models.PositiveIntegerField(default=0)
    retry_at = models.DateTimeField(null=True)
    revision = models.CharField(max_length=32)


class StaffSession(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(User, on_delete=models.CASCADE)
    created_at = models.DateTimeField(default=timezone.now)
    last_seen_at = models.DateTimeField()
    expires_at = models.DateTimeField(db_index=True)
    revoked_at = models.DateTimeField(null=True)
    ip_address = models.GenericIPAddressField(null=True)
    user_agent = models.CharField(max_length=255, blank=True)
    verified_at = models.DateTimeField()
    method = models.CharField(max_length=12)
    factor_revision = models.CharField(max_length=32)
    admin_started_at = models.DateTimeField(null=True)
    admin_last_seen_at = models.DateTimeField(null=True)
    confirmed_at = models.DateTimeField(null=True)

    class Meta:
        indexes = [
            models.Index(fields=["user", "revoked_at"], name="staff_active"),
        ]


class SecurityEvent(models.Model):
    occurred_at = models.DateTimeField(default=timezone.now)
    last_at = models.DateTimeField(default=timezone.now)
    count = models.PositiveIntegerField(default=1)
    category = models.CharField(max_length=16)
    event_type = models.CharField(max_length=32)
    outcome = models.CharField(max_length=16)
    actor_id = models.PositiveBigIntegerField(null=True)
    target_type = models.CharField(max_length=40)
    target_id = models.PositiveBigIntegerField(null=True)
    ip_address = models.GenericIPAddressField(null=True)
    request_id = models.UUIDField(default=uuid.uuid4, db_index=True)
    log_entry_id = models.PositiveBigIntegerField(null=True)
    changes = models.JSONField(default=dict)
    bucket = models.CharField(max_length=64, null=True, unique=True)

    class Meta:
        verbose_name = "событие безопасности"
        verbose_name_plural = "Журнал безопасности"
        indexes = [
            models.Index(fields=["category", "occurred_at"]),
            models.Index(fields=["actor_id", "occurred_at"]),
            models.Index(fields=["event_type", "occurred_at"]),
        ]

    def __str__(self):
        return f"{self.event_type} - {self.pk}"


class SecurityNotice(models.Model):
    event = models.ForeignKey(SecurityEvent, on_delete=models.CASCADE)
    kind = models.CharField(max_length=32)
    recipient_type = models.CharField(max_length=20)
    dedup_key = models.CharField(max_length=100, unique=True)
    destination = models.TextField(blank=True)
    status = models.CharField(max_length=12, default="pending")
    attempts = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    next_attempt_at = models.DateTimeField(default=timezone.now)
    sent_at = models.DateTimeField(null=True)

    class Meta:
        verbose_name = "уведомление безопасности"
        verbose_name_plural = "Доставка уведомлений безопасности"
        indexes = [models.Index(fields=["status", "next_attempt_at"])]
        constraints = [
            models.UniqueConstraint(
                fields=["event", "recipient_type"],
                name="security_event_recipient",
            ),
        ]


class Letter(models.Model):
    sender = models.ForeignKey(
        User, on_delete=models.CASCADE, null=True, related_name="+",
    )
    recipient = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name="+",
    )
    body = models.TextField()
    created = models.DateTimeField(auto_now_add=True)
    read = models.BooleanField(default=False)
    picture = models.BinaryField(null=True)
    cartoon = models.ForeignKey(
        "cartoons.Cartoon", null=True, on_delete=models.SET_NULL,
    )
    evidence = models.ManyToManyField("self", symmetrical=False)

    class Meta:
        indexes = [
            models.Index(fields=["recipient", "read"]),
            models.Index(fields=["sender", "recipient", "id"]),
        ]


class MailIgnore(models.Model):
    owner = models.ForeignKey(User, on_delete=models.CASCADE, related_name="+")
    peer = models.ForeignKey(User, on_delete=models.CASCADE, related_name="+")

    class Meta:
        unique_together = [("owner", "peer")]


class MailTyping(models.Model):
    sender = models.OneToOneField(
        User, on_delete=models.CASCADE, primary_key=True
    )
    recipient = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name="+"
    )
    until = models.DateTimeField()


class Studio(ProfileBadge):
    ignored = models.ManyToManyField(User, related_name="+", blank=True)
    ignored_by = models.ManyToManyField(User, related_name="+", blank=True)
    scary_allowed = models.BooleanField(default=False)

    def save(self, *args, **kwargs):
        if not self.scary_allowed:
            self.scary = False
        return super().save(*args, **kwargs)

    handle = models.SlugField(max_length=40, unique=True, null=True)
    favorites = models.ManyToManyField(Cartoon, related_name="+")
    subscriptions = models.ManyToManyField(User, related_name="+")
    following = models.ManyToManyField(
        "self", symmetrical=False, related_name="studio_followers",
    )

    @property
    def profile_url(self):
        from django.urls import reverse

        if self.handle:
            return reverse("studio_profile", args=[self.handle])
        return reverse("studio", args=[self.pk])

    @property
    def avatar_url(self):
        from .views import _get_user_avatar_url

        c = self.avatar
        if (c and c.studio_id == self.pk and c.preview
                and c.in_album and not c.is_draft):
            return c.preview.url
        return _get_user_avatar_url(None)

    name = models.CharField(max_length=48, unique=True)
    founder = models.ForeignKey(
        User, null=True, on_delete=models.SET_NULL, related_name="+"
    )
    director = models.ForeignKey(
        User, null=True, on_delete=models.SET_NULL, related_name="+"
    )
    created = models.DateTimeField(auto_now_add=True)
    since = models.DateTimeField(default=timezone.now)
    protected = models.BooleanField(default=True)
    muted = models.BooleanField(default=False)
    closing = models.DateTimeField(null=True)
    rules = models.JSONField(default=dict)
    about = models.CharField(max_length=500, blank=True)
    tags = models.CharField(max_length=100, blank=True)
    hiring = models.CharField(max_length=100, blank=True)
    avatar = models.ForeignKey(
        Cartoon, null=True, on_delete=models.SET_NULL, related_name="+"
    )
    scary = models.BooleanField(default=False)
    revision = models.PositiveIntegerField(default=0)

    def __str__(self):
        return self.name

    def balance(self):
        return (
            self.leafentry_set.aggregate(total=models.Sum("amount"))[
                "total"
            ]
            or 0
        )


class Seat(models.Model):
    quiet = models.BooleanField(default=False)
    correspondent = models.BooleanField(default=False)
    studio = models.ForeignKey(Studio, on_delete=models.CASCADE)
    user = models.ForeignKey(User, on_delete=models.CASCADE)
    state = models.CharField(max_length=12, default="member")
    joined = models.DateTimeField(default=timezone.now)
    roles = models.JSONField(default=list)
    craft = models.CharField(max_length=100, blank=True)
    voting = models.BooleanField(default=True)
    candidate = models.BooleanField(default=False)
    silent = models.BooleanField(default=False)

    class Meta:
        unique_together = [("studio", "user")]


class StudioPost(models.Model):
    picture = models.BinaryField(null=True)
    attachment = models.ForeignKey(
        Cartoon, null=True, on_delete=models.SET_NULL, related_name="+",
    )
    unread = models.BooleanField(default=False)
    unseen = models.ManyToManyField(Seat, related_name="unread_posts")

    peer = models.ForeignKey(
        User, on_delete=models.CASCADE, null=True, related_name="+",
    )
    studio = models.ForeignKey(Studio, on_delete=models.CASCADE)
    author = models.ForeignKey(User, null=True, on_delete=models.SET_NULL)
    kind = models.CharField(max_length=24)
    text = models.TextField()
    created = models.DateTimeField(auto_now_add=True)
    ends = models.DateTimeField(null=True)
    data = models.JSONField(default=dict)
    parent = models.ForeignKey(
        "self", null=True, on_delete=models.CASCADE
    )
    cartoon = models.ForeignKey(
        Cartoon, null=True, on_delete=models.CASCADE
    )
    hidden = models.BooleanField(default=False)


class Credit(models.Model):
    cartoon = models.ForeignKey(Cartoon, on_delete=models.CASCADE)
    user = models.ForeignKey(User, on_delete=models.CASCADE)
    craft = models.CharField(max_length=100)
    confirmed = models.BooleanField(default=False)

    class Meta:
        unique_together = [("cartoon", "user")]


class StudioSettings(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE)
    blocked = models.ManyToManyField(Studio, related_name="blockers")
    following = models.ManyToManyField(Studio, related_name="followers")
    invites = models.BooleanField(default=True)
    alerts = models.BooleanField(default=True)


class StudioTyping(models.Model):
    studio = models.ForeignKey(Studio, on_delete=models.CASCADE)
    author = models.ForeignKey(User, on_delete=models.CASCADE)
    channel = models.CharField(max_length=32)
    expires = models.DateTimeField()

    class Meta:
        unique_together = [("studio", "author", "channel")]
