import importlib.util
import os
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch


path = Path(__file__).resolve().parents[1] / "aws" / "provision-api-readonly-user.py"
spec = importlib.util.spec_from_file_location("provision_api_readonly_user", path)
provision = importlib.util.module_from_spec(spec)
spec.loader.exec_module(provision)


class ProvisionApiReadonlyUserTests(unittest.TestCase):
    def test_secret_name_is_not_logged_when_secret_is_updated_or_created(self):
        class SecretNotFound(Exception):
            pass

        for secret_exists in (True, False):
            with self.subTest(secret_exists=secret_exists):
                client = MagicMock()
                client.exceptions.ResourceNotFoundException = SecretNotFound
                client.get_secret_value.return_value = {"SecretString": "master-dsn"}
                client.describe_secret.return_value = {"ARN": "secret-arn"}
                if not secret_exists:
                    client.describe_secret.side_effect = SecretNotFound()
                    client.create_secret.return_value = {"ARN": "secret-arn"}

                connection = MagicMock()
                connection.info = SimpleNamespace(dbname="comunio", host="db.example", port=5432)
                connect = MagicMock()
                connect.return_value.__enter__.return_value = connection
                output, errors = StringIO(), StringIO()
                env = {
                    "MASTER_DATABASE_URL_SECRET_ARN": "master-secret",
                    "API_DATABASE_URL_SECRET_NAME": "private-secret-name",
                    "API_DATABASE_ROLE": "reader",
                }

                with patch.dict(os.environ, env), \
                     patch.object(provision.boto3, "client", return_value=client), \
                     patch.object(provision.psycopg2, "connect", connect), \
                     patch.object(provision.secrets, "choice", return_value="x"), \
                     redirect_stdout(output), redirect_stderr(errors):
                    provision.main()

                client.put_secret_value.assert_called_once_with(
                    SecretId="secret-arn",
                    SecretString="postgresql://reader:" + "x" * 32 + "@db.example:5432/comunio?sslmode=require",
                )
                self.assertEqual(client.create_secret.call_count, 0 if secret_exists else 1)
                self.assertEqual(output.getvalue(), "Provisioned read-only database role reader.\n")
                self.assertEqual(errors.getvalue(), "")


if __name__ == "__main__":
    unittest.main()
