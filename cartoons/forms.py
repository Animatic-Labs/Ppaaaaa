from django import forms
from django.contrib.auth.forms import UserCreationForm
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from . import ratelimit

DISPOSABLE_DOMAINS = frozenset({
    "10minutemail.com", "10minutemail.net", "dispostable.com",
    "getnada.com", "grr.la", "guerrillamail.com", "guerrillamail.de",
    "guerrillamail.info", "guerrillamail.net", "guerrillamail.org",
    "guerrillamailblock.com", "maildrop.cc", "mailinator.com",
    "sharklasers.com", "spam4.me", "temp-mail.org", "throwawaymail.com",
    "yopmail.com", "yopmail.fr", "yopmail.net",
})


class CustomUserCreationForm(UserCreationForm):
    email = forms.EmailField(required=True, label='Email',
                             widget=forms.EmailInput(attrs={'class': 'form-con\
trol'}))
    agree_to_terms = forms.BooleanField(
        required=True,
        label='Я согласен с условиями обработки персональных данных',
        error_messages={
            'required': (
                'Необходимо согласиться с условиями обработки '
                'персональных данных.'
            ),
        },
    )

    class Meta:
        model = User
        fields = ('username', 'email', 'password1', 'password2')

    def clean_username(self):
        from .models import Studio

        username = self.cleaned_data.get("username", "")
        if Studio.objects.filter(handle__iexact=username).exists():
            raise ValidationError("Этот C-key уже занят студией.")
        if len(username) > 15:
            raise ValidationError(
                'C-key не может быть длиннее 15 символов.')
        return username

    def clean_email(self):
        email = self.cleaned_data.get('email')

        # Проверка на дубликат в базе
        if User.objects.filter(email=email).exists():
            raise ValidationError('Пользователь с таким email уже существует.')

        if self.request is not None:
            limited = ratelimit.hit(self.request, "register")
            if limited:
                raise ValidationError(limited)

        domain = email.rsplit("@", 1)[1]
        try:
            domain = domain.encode("idna").decode("ascii").lower().rstrip(".")
        except UnicodeError:
            raise ValidationError("Некорректный домен email.") from None
        while domain:
            if domain in DISPOSABLE_DOMAINS:
                raise ValidationError(
                    "Одноразовые email-адреса не разрешены."
                )
            domain = domain.partition(".")[2]

        return email

    def __init__(self, *args, request=None, **kwargs):
        self.request = request
        super().__init__(*args, **kwargs)
        self.fields['username'].widget.attrs.update(
            {'class': 'form-control', 'maxlength': 15})
        self.fields['password1'].widget.attrs.update({'class': 'form-control'})
        self.fields['password2'].widget.attrs.update({'class': 'form-control'})
        self.fields['username'].label = 'C-key'
        self.fields['username'].help_text = (
            'Используется для входа на сайт и в ссылке на профиль. '
            'Обязательное поле. Не более 15 символов. Только буквы, '
            'цифры и символы @/./+/-/_.'
        )
        self.fields['password1'].help_text = 'Пароль должен содержать минимум \
8 символов и не может быть слишком простым или состоять только из цифр.'
        self.fields['password2'].help_text = 'Введите тот же пароль для подтве\
рждения.'
        self.fields['agree_to_terms'].widget.attrs.update(
            {'class': 'form-check-input'})
