from unittest.mock import patch

from django.contrib.auth.models import User
from django.core import mail
from django.test import Client, TestCase
from django.urls import reverse

from cartoons.forms import CustomUserCreationForm
from cartoons.models import Cartoon, EmailVerificationToken


def _valid_data(**overrides):
    data = {
        'username': 'newuser',
        'email': 'newuser@example.com',
        'password1': 'SuperStrongPass123',
        'password2': 'SuperStrongPass123',
        'agree_to_terms': True,
    }
    data.update(overrides)
    return data


class RegistrationFormTests(TestCase):
    def test_activation_requires_email_link(self):
        url = reverse("register")
        self.client.post(url, _valid_data(email="a@mailinator.com"))
        self.assertFalse(User.objects.filter(username="newuser").exists())
        self.assertEqual(len(mail.outbox), 0)
        self.client.post(url, _valid_data())
        user = User.objects.get(username="newuser")
        self.assertFalse(user.is_active)
        token = EmailVerificationToken.objects.get(user=user)
        link = reverse("verify_email", args=[token.token])
        self.assertEqual(mail.outbox[0].to, [user.email])
        self.assertIn(link, mail.outbox[0].body)
        self.client.get(link)
        user.refresh_from_db()
        self.assertTrue(user.is_active)

    def test_registration_returns_to_editor_with_draft(self):
        url = reverse("register") + "?editor=1&draft=guest-id&version=v1"
        self.client.post(url, _valid_data())
        user = User.objects.get(username="newuser")
        token = EmailVerificationToken.objects.get(user=user)
        link = reverse("verify_email", args=[token.token])
        target = reverse("editor_create") + "?recover=1"
        self.assertRedirects(self.client.get(link), target)
        self.assertContains(self.client.get(target), '"id": "guest-id"')
        other = Client()
        other.force_login(User.objects.create_user("other"))
        self.assertNotContains(other.get(target), '"id": "guest-id"')

    def test_normal_registration_keeps_verification_page(self):
        self.client.post(reverse("register"), _valid_data())
        user = User.objects.get(username="newuser")
        token = EmailVerificationToken.objects.get(user=user)
        response = self.client.get(
            reverse("verify_email", args=[token.token])
        )
        self.assertTemplateUsed(
            response, "registration/verification_success.html"
        )

    def test_registration_returns_to_cartoon(self):
        cartoon = Cartoon.objects.create(title="Anonymous")
        target = reverse("detail", args=[cartoon.pk])
        url = reverse("register") + f"?download={cartoon.pk}"
        self.client.post(url, _valid_data())
        user = User.objects.get(username="newuser")
        token = EmailVerificationToken.objects.get(user=user)
        link = reverse("verify_email", args=[token.token])
        self.assertRedirects(self.client.get(link), target)
        self.assertEqual(int(self.client.session["_auth_user_id"]), user.pk)
        self.assertNotIn("pending_cartoon_return", self.client.session)

    def test_registration_ignores_external_download_return(self):
        url = reverse("register") + "?download=https://example.com"
        self.client.post(url, _valid_data())
        self.assertNotIn("pending_cartoon_return", self.client.session)
        user = User.objects.get(username="newuser")
        token = EmailVerificationToken.objects.get(user=user)
        response = self.client.get(
            reverse("verify_email", args=[token.token])
        )
        self.assertTemplateUsed(
            response, "registration/verification_success.html"
        )

    def test_requires_agree_to_terms(self):
        data = _valid_data(agree_to_terms=False)
        form = CustomUserCreationForm(data)
        self.assertFalse(form.is_valid())
        self.assertIn('agree_to_terms', form.errors)

    def test_rejects_duplicate_email(self):
        User.objects.create_user(
            username='existing', email='taken@example.com', password='x')
        data = _valid_data(email='taken@example.com')
        form = CustomUserCreationForm(data)
        self.assertFalse(form.is_valid())
        self.assertIn('email', form.errors)

    @patch("requests.sessions.Session.request")
    def test_local_validation(self, request):
        for domain in ("mailinator.com", "sub.YOPMAIL.com",
                       "temp-mail.org", "ｍailinator.com", "invalid"):
            with self.subTest(domain=domain):
                form = CustomUserCreationForm(_valid_data(email="a@" + domain))
                self.assertIn("email", form.errors)
        for domain in ("notmailinator.com", "yopmail.com.example.org"):
            form = CustomUserCreationForm(_valid_data(email="a&b@" + domain))
            self.assertTrue(form.is_valid(), form.errors)
        request.assert_not_called()

    def test_privacy_link(self):
        page = self.client.get(reverse("register"))
        self.assertContains(page, 'class="privacy-link"')
        self.assertContains(page, reverse("privacy_policy"))

    def test_username_over_15_chars_rejected(self):
        data = _valid_data(username='a' * 16)
        form = CustomUserCreationForm(data)
        self.assertFalse(form.is_valid())
        self.assertIn('username', form.errors)

    def test_username_exactly_15_chars_accepted(self):
        data = _valid_data(username='a' * 15)
        form = CustomUserCreationForm(data)
        self.assertTrue(form.is_valid(), form.errors)
