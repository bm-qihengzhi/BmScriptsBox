"""
Copyright (c) 2026 綦恒智
Email: bmscriptsbox@163.com
SPDX-License-Identifier: MIT
SPDX-License-Identifier: LicenseRef-Commons-Clause
"""
from .remote import RemoteManifestProvider
from .packages import PackagesManager, PYTORCH_INDEX_BASE, PYTORCH_VARIANTS
__all__ = ['RemoteManifestProvider', 'PackagesManager',
           'PYTORCH_INDEX_BASE', 'PYTORCH_VARIANTS']