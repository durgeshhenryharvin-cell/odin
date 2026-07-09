"""Auth unit tests — password hashing and the public_user permission view.
These are pure functions; no Mongo or server needed."""
import auth


def test_password_hash_roundtrip():
    h = auth.hash_password("s3cret!")
    assert h.startswith("pbkdf2$")
    assert auth.verify_password("s3cret!", h) is True
    assert auth.verify_password("wrong", h) is False


def test_password_hash_is_salted():
    # same password → different stored hashes (random salt)
    assert auth.hash_password("abc123") != auth.hash_password("abc123")


def test_verify_rejects_garbage():
    assert auth.verify_password("x", "not-a-valid-hash") is False


def test_admin_gets_all_permissions():
    u = {"email": "a@x.com", "role": "admin", "perms": {"download": False}}
    pub = auth.public_user(u)
    assert pub["is_admin"] is True
    assert pub["perms"] == auth.ALL_PERMS      # admin perms are forced on


def test_user_gets_default_permissions():
    u = {"email": "u@x.com", "role": "user", "perms": {}}
    pub = auth.public_user(u)
    assert pub["is_admin"] is False
    assert pub["perms"] == auth.DEFAULT_PERMS  # download-only by default


def test_user_partial_perms_merge_over_defaults():
    u = {"email": "u@x.com", "role": "user", "perms": {"generate": True}}
    pub = auth.public_user(u)
    assert pub["perms"]["generate"] is True
    assert pub["perms"]["download"] is True    # default retained
    assert pub["perms"]["upload"] is False
