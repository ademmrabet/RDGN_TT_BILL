from ttbill.auth import hash_password, verify_password


def test_password_hash_is_salted_and_verifiable():
    password = "CorrectHorseBatteryStaple!"
    stored = hash_password(password)
    assert stored.startswith("pbkdf2_sha256$600000$")
    assert stored != password
    assert hash_password(password) != stored
    assert verify_password(password, stored)
    assert not verify_password("incorrect", stored)


def test_password_setup_requires_minimum_length():
    try:
        hash_password("too-short")
    except ValueError as error:
        assert "12 characters" in str(error)
    else:
        raise AssertionError("Short password should be rejected")
