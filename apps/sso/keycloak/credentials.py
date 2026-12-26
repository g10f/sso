"""Conversion of password hashes and TOTP secrets between Django and Keycloak, in both directions."""
import json
from base64 import b32decode, b32encode, b64encode

DJANGO_TO_KEYCLOAK_ALGORITHM = {'pbkdf2_sha256': 'pbkdf2-sha256', 'pbkdf2_sha1': 'pbkdf2'}
ARGON2_VERSIONS = {'1.0': 16, '1.3': 19}


def password_to_keycloak(encoded):
    """Returns None for an unusable password. Raises ValueError for a hash that Keycloak can't verify."""
    if not encoded or encoded.startswith('!'):
        return None
    algorithm, _, rest = encoded.partition('$')
    if algorithm not in DJANGO_TO_KEYCLOAK_ALGORITHM:
        raise ValueError(f'password hash algorithm {algorithm} is not supported')
    iterations, salt, value = rest.split('$')
    return {
        'type': 'password',
        # Django uses the characters of the salt as bytes, Keycloak expects the bytes base64 encoded
        'secretData': json.dumps({'value': value, 'salt': b64encode(salt.encode()).decode()}),
        'credentialData': json.dumps({'hashIterations': int(iterations),
                                      'algorithm': DJANGO_TO_KEYCLOAK_ALGORITHM[algorithm]}),
    }


def password_from_keycloak(credential):
    """Encoded password for Django's Argon2PasswordHasher. Raises ValueError for another algorithm."""
    secret, data = json.loads(credential['secretData']), json.loads(credential['credentialData'])
    if data['algorithm'] != 'argon2':
        raise ValueError(f"password hash algorithm {data['algorithm']} is not supported")
    parameters = {name: values[0] for name, values in data['additionalParameters'].items()}
    version = ARGON2_VERSIONS[parameters['version']]
    costs = f"m={parameters['memory']},t={data['hashIterations']},p={parameters['parallelism']}"
    # the Argon2 string format has no base64 padding
    salt, value = secret['salt'].rstrip('='), secret['value'].rstrip('=')
    return f"argon2$argon2{parameters['type']}$v={version}${costs}${salt}${value}"


def totp_to_keycloak(device):
    return {
        'type': 'otp',
        'userLabel': device.name or 'TOTP',
        'secretData': json.dumps({'value': b32encode(device.bin_key).decode().rstrip('=')}),
        'credentialData': json.dumps({'subType': 'totp', 'digits': device.digits, 'period': device.step, 'counter': 0,
                                      'algorithm': 'HmacSHA1', 'secretEncoding': 'BASE32'}),
    }


def totp_from_keycloak(credential):
    """Field values for a TOTPDevice."""
    secret, data = json.loads(credential['secretData'])['value'], json.loads(credential['credentialData'])
    if data['subType'] != 'totp' or data['algorithm'] != 'HmacSHA1':
        raise ValueError(f"OTP type {data['subType']} {data['algorithm']} is not supported")
    if data.get('secretEncoding') == 'BASE32':
        key = b32decode(secret + '=' * (-len(secret) % 8))
    else:
        # secrets that Keycloak creates itself are plain characters
        key = secret.encode()
    return {'key': key.hex(), 'digits': data['digits'], 'step': data['period']}
