import sys
import unittest

from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING
from unittest import mock

from faker import Faker

from django.core.files.base import ContentFile
from django.test import TestCase

from leukeleu_django_gdpr.anonymize import BaseAnonymizer, is_anonymizer_function
from tests.custom_users.models import CustomUser

if TYPE_CHECKING:
    # Deliberately unavailable at runtime, see test_type_checking_only_annotations
    from django.db.models import Field, Model  # noqa: TC004


def _get_models():
    return {
        "custom_users.CustomUser": {
            "fields": {
                "username": {
                    "pii": True,
                },
                "first_name": {
                    "pii": True,
                },
                "last_name": {
                    "pii": True,
                },
                "avatar": {
                    "pii": True,
                },
            }
        },
    }


patch_get_models = mock.patch(
    "leukeleu_django_gdpr.anonymize.get_models_from_gdpr_yml",
    return_value=_get_models(),
)


class AnonymizerTest(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()

        patch_get_models.start()
        cls.addClassCleanup(patch_get_models.stop)

    def setUp(self):
        self.user = CustomUser.objects.create(
            username="User",
            first_name="John",
            avatar=ContentFile(
                Faker().image(image_format="png"), name="test_image.png"
            ),
        )
        self.superuser = CustomUser.objects.create(username="Super", is_superuser=True)
        self.staffuser = CustomUser.objects.create(username="Staff", is_staff=True)

    def test_empty_fields_are_skipped(self):
        user_without_last_name = CustomUser.objects.create(
            first_name="First name",
        )
        self.assertEqual(user_without_last_name.last_name, "")

        BaseAnonymizer().anonymize()
        user_without_last_name.refresh_from_db()

        # This should be different now
        self.assertNotEqual(user_without_last_name.first_name, "First name")

        # Last name should still be empty
        self.assertEqual(user_without_last_name.last_name, "")

    def test_username_anonymization(self):
        self.assertEqual(self.user.username, "User")
        self.assertEqual(self.superuser.username, "Super")
        self.assertEqual(self.staffuser.username, "Staff")

        BaseAnonymizer().anonymize()

        self.user.refresh_from_db()
        self.superuser.refresh_from_db()
        self.staffuser.refresh_from_db()

        # This should be different now
        self.assertNotEqual(self.user.username, "User")

        # These should still equal the original usernames
        self.assertEqual(self.superuser.username, "Super")
        self.assertEqual(self.staffuser.username, "Staff")

    def test_imagefield_anonymization(self):
        original_image_data = self.user.avatar.read()
        original_path = self.user.avatar.path

        BaseAnonymizer().anonymize()

        self.user.refresh_from_db()

        self.assertNotEqual(self.user.avatar.read(), original_image_data)
        self.assertNotEqual(Path(self.user.avatar.path).name, Path(original_path).name)
        self.assertEqual(Path(self.user.avatar.path).parent, Path(original_path).parent)

    def test_imagefield_anonymization_no_image(self):
        user_missing_avatar = CustomUser.objects.create(
            username="User_missing_avatar",
            first_name="Carol",
            avatar=str(
                Path(CustomUser.avatar.field.storage.base_location)
                / "does-not-exist.png"
            ),
        )

        original_path = user_missing_avatar.avatar.path
        self.assertFalse(Path(original_path).is_file())

        BaseAnonymizer().anonymize()

        user_missing_avatar.refresh_from_db()

        self.assertTrue(Path(user_missing_avatar.avatar.path).is_file())
        self.assertFalse(Path(original_path).is_file())

    def test_excluded_fields(self):
        class Anonymizer(BaseAnonymizer):
            excluded_fields = [
                "custom_users.CustomUser.username",
            ]

        self.assertEqual(self.user.username, "User")
        Anonymizer().anonymize()
        self.user.refresh_from_db()

        # This should still equal the original username
        self.assertEqual(self.user.username, "User")

    def test_extra_fieldtypes(self):
        class Anonymizer(BaseAnonymizer):
            extra_fieldtype_overrides = {
                "CharField": lambda: "Foo",
            }

            def get_field_overrides(self):
                return {}

        self.assertEqual(self.user.first_name, "John")
        Anonymizer().anonymize()
        self.user.refresh_from_db()
        self.assertEqual(self.user.first_name, "Foo")

    def test_extra_qs_overrides(self):
        class Anonymizer(BaseAnonymizer):
            extra_qs_overrides = {
                # By default superusers would be skipped
                "custom_users.CustomUser": CustomUser._base_manager.all(),
            }

        self.assertEqual(self.superuser.username, "Super")
        Anonymizer().anonymize()
        self.superuser.refresh_from_db()

        # This should be different now
        self.assertNotEqual(self.superuser.username, "Super")

    def test_extra_field_overrides(self):
        class Anonymizer(BaseAnonymizer):
            extra_field_overrides = {
                "custom_users.CustomUser.username": lambda: "Foo",
            }

        self.assertEqual(self.user.username, "User")
        Anonymizer().anonymize()
        self.user.refresh_from_db()
        self.assertEqual(self.user.username, "Foo")

    def test_multiple_runs_while_new_data_is_added(self):
        class Anonymizer(BaseAnonymizer):
            extra_qs_overrides = {
                "custom_users.CustomUser": CustomUser._base_manager.all(),
            }

        Anonymizer().anonymize()
        new_user = CustomUser.objects.create(username="NewUser")
        Anonymizer().anonymize()
        new_user.refresh_from_db()
        self.assertNotEqual(new_user.username, "NewUser")

    def test_bulk_update_only_called_with_updated_fields(self):
        CustomUser.objects.all().delete()

        # Last name and username are empty so should not be added to the bulk update
        CustomUser.objects.create(first_name="First name")

        with mock.patch.object(CustomUser.objects, "bulk_update") as mock_bulk_update:
            BaseAnonymizer().anonymize()
            args, kwargs = mock_bulk_update.call_args  # noqa: RUF059
            update_fields_args = args[1]
            self.assertEqual(update_fields_args, {"first_name"})

    def test_bulk_update_only_called_if_fields_to_update(self):
        CustomUser.objects.all().delete()

        # All fields empty so nothing to (bulk) update
        CustomUser.objects.create()

        with mock.patch.object(CustomUser.objects, "bulk_update") as mock_bulk_update:
            BaseAnonymizer().anonymize()
            self.assertRaises(AssertionError, mock_bulk_update.assert_called_once)


class IsAnonymizerFunctionTest(TestCase):
    def test_named_functions(self) -> None:
        def no_arguments():
            pass

        def default_arguments(arg="test"):
            pass

        def anonymizer_function(obj, field):
            pass

        def needs_arguments(arg):
            pass

        def needs_keyword_arguments(*, kwarg):
            pass

        self.assertFalse(is_anonymizer_function(no_arguments))
        self.assertFalse(is_anonymizer_function(default_arguments))
        self.assertTrue(is_anonymizer_function(anonymizer_function))

        with self.assertRaises(TypeError):
            is_anonymizer_function(needs_arguments)

        with self.assertRaises(TypeError):
            is_anonymizer_function(needs_keyword_arguments)

    def test_lambdas(self) -> None:
        self.assertFalse(is_anonymizer_function(lambda: None))
        self.assertFalse(is_anonymizer_function(lambda arg="test": None))
        self.assertTrue(is_anonymizer_function(lambda obj, field: None))

        with self.assertRaises(TypeError):
            is_anonymizer_function(lambda arg: None)

    def test_partial(self) -> None:
        def needs_arguments(arg):
            pass

        def with_defaults(arg, default_arg=None):
            pass

        def anonymizer_function_with_extra(obj, field, extra):
            pass

        self.assertFalse(is_anonymizer_function(partial(needs_arguments, arg=None)))
        self.assertFalse(is_anonymizer_function(partial(with_defaults, arg=None)))
        self.assertFalse(
            is_anonymizer_function(partial(with_defaults, arg=None, default_arg=None))
        )
        self.assertTrue(partial(anonymizer_function_with_extra, extra=None))

    def test_varargs(self) -> None:
        def with_args(*args):
            pass

        def with_kwargs(**kwargs):
            pass

        def with_args_and_kwargs(*args, **kwargs):
            pass

        self.assertFalse(is_anonymizer_function(with_args))
        self.assertFalse(is_anonymizer_function(with_kwargs))
        self.assertFalse(is_anonymizer_function(with_args_and_kwargs))

        self.assertFalse(is_anonymizer_function(lambda *args: None))
        self.assertFalse(is_anonymizer_function(lambda **kwargs: None))

    @unittest.skipUnless(
        sys.version_info >= (3, 14),
        "Annotations are evaluated eagerly at definition time before Python 3.14",
    )
    def test_type_checking_only_annotations(self) -> None:
        # Field and Model are only imported under TYPE_CHECKING, so evaluating
        # these annotations would raise a NameError.
        def anonymizer_function(obj: Model, field: Field) -> str:
            return ""

        def no_arguments() -> Model:
            pass

        self.assertTrue(is_anonymizer_function(anonymizer_function))
        self.assertFalse(is_anonymizer_function(no_arguments))
