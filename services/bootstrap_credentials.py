"""Initial credentials are supplied by the operator, never embedded in source."""
import os


def admin_credentials():
    username = os.environ.get('PLATFORM_ADMIN_USERNAME', 'admin').strip()
    password = os.environ.get('PLATFORM_ADMIN_PASSWORD', '')
    if not username or len(username) > 10 or len(password) < 12 or not password.strip():
        raise RuntimeError('请设置 PLATFORM_ADMIN_USERNAME（最多10字符）和 PLATFORM_ADMIN_PASSWORD（至少12字符）')
    return username, password
