"""Password-encrypted full-state backup vault.

Export bundles the entire SQLite state plus secret sidecar files into a
single AES-256-GCM encrypted archive that any fresh deployment can import.
"""
