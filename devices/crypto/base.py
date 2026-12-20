from abc import ABC, abstractmethod

__all__ = ("PasswordCipher",)


class PasswordCipher(ABC):
    """
    Abstract base class defining the interface for password encryption/decryption.
    """

    magic: str

    @abstractmethod
    def encrypt(self, value: str, key: str = "") -> str:
        """
        Encrypt a password.

        The key parameter is optional but may be required for certain algorithms.
        """

    @abstractmethod
    def _decrypt(self, value: str, key: str) -> str:
        """
        Decrypt a value that starts with the magic string.

        Raise an exception if the value is malformed.
        """

    def decrypt(self, value: str, key: str = "") -> str:
        """
        Decrypt a password, or return it unchanged if it is not encrypted.

        The key parameter is optional but may be required for certain algorithms.
        """
        if not value:
            return ""
        if not self.is_encrypted(value, key=key):
            return value
        return self._decrypt(value, key)

    def is_encrypted(self, value: str, key: str = "") -> bool:
        """
        Check if a value is a complete encrypted password, not only if it starts with
        the magic string.
        """
        if not value or not value.startswith(self.magic):
            return False
        try:
            self._decrypt(value, key)
        except Exception:
            # A malformed value is a plain password that starts with the magic string
            return False
        return True
