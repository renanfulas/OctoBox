"""Leitura das variáveis de ambiente e configuração de hosts e cache."""

from __future__ import annotations

import ipaddress
import os
import socket

from django.core.exceptions import ImproperlyConfigured

from shared_support.box_runtime import build_box_cache_key_prefix


def env_bool(name, default=False):
    raw_value = os.getenv(name)
    if raw_value is None:
        return default
    return raw_value.strip().lower() in {'1', 'true', 'yes', 'on'}


def env_int(name, default=0):
    raw_value = os.getenv(name)
    if raw_value is None:
        return default
    try:
        return int(raw_value.strip())
    except (TypeError, ValueError):
        return default


def env_float(name, default=0.0):
    raw_value = os.getenv(name)
    if raw_value is None:
        return default
    try:
        return float(raw_value.strip())
    except (TypeError, ValueError):
        return default


def env_list(name, default=''):
    raw_value = os.getenv(name, default)
    return [item.strip() for item in raw_value.split(',') if item.strip()]


def env_str(name, default=''):
    return os.getenv(name, default).strip()


def env_list_alias(names, default=''):
    for name in names:
        raw_value = os.getenv(name)
        if raw_value is not None and raw_value.strip():
            return env_list(name)
    return env_list(names[0], default)


def build_https_trusted_origins(hosts):
    origins = []
    for host in hosts:
        normalized_host = host.strip()
        if not normalized_host:
            continue
        origins.append(f'https://{normalized_host}')
    return sorted(dict.fromkeys(origins))


def merge_public_host_contract(allowed_hosts, trusted_origins, extra_hosts=()):
    merged_hosts = [host.strip() for host in allowed_hosts if host and host.strip()]
    merged_origins = [origin.strip().rstrip('/') for origin in trusted_origins if origin and origin.strip()]

    for host in extra_hosts:
        normalized_host = host.strip()
        if not normalized_host:
            continue
        merged_hosts.append(normalized_host)
        merged_origins.append(f'https://{normalized_host}')

    return sorted(dict.fromkeys(merged_hosts)), sorted(dict.fromkeys(merged_origins))


def is_local_runtime_mode():
    return env_bool('DJANGO_DEBUG', False) or env_str('DJANGO_ENV').lower() == 'development'


def local_private_network_hosts():
    hosts = []
    candidates = {'localhost', '127.0.0.1', socket.gethostname()}
    try:
        candidates.update(socket.gethostbyname_ex(socket.gethostname())[2])
    except socket.gaierror:
        pass
    try:
        for family, _, _, _, sockaddr in socket.getaddrinfo(socket.gethostname(), None):
            if family == socket.AF_INET and sockaddr:
                candidates.add(sockaddr[0])
    except socket.gaierror:
        pass

    for candidate in candidates:
        try:
            address = ipaddress.ip_address(candidate)
        except ValueError:
            hosts.append(candidate)
            continue
        if address.version == 4 and (address.is_private or address.is_loopback):
            hosts.append(candidate)

    return sorted(dict.fromkeys(hosts))


def build_cache_config(*, key_prefix_override=None, key_function=None):
    """Monta a config de um alias de CACHES.

    key_prefix_override: quando passado, substitui o KEY_PREFIX calculado por
    build_box_cache_key_prefix(). Existe para os aliases 'sessions' e
    'platform' (ver Onda 4, docs/plans/ondas-correcao-tenancy-billing-
    2026-08-25.md) terem namespace PRÓPRIO e ESTÁVEL, deliberadamente
    diferente do 'default' — nunca devem colidir nem ganhar KEY_FUNCTION.

    key_function: callable (ou dotted path) passado como KEY_FUNCTION do
    alias. Só o 'default' recebe — particiona toda chave pelo schema ATIVO
    NO MOMENTO DA CHAMADA (diferente de KEY_PREFIX, congelado no boot).
    Ver shared_support.box_runtime.box_partitioned_key_function.
    """
    cache_url = env_str('REDIS_URL') or env_str('CACHE_URL')
    cache_key_prefix = key_prefix_override or build_box_cache_key_prefix(env_str('CACHE_KEY_PREFIX', 'octobox'))
    if cache_url:
        config = {
            'BACKEND': 'django_redis.cache.RedisCache',
            'LOCATION': cache_url,
            'OPTIONS': {
                'CLIENT_CLASS': 'django_redis.client.DefaultClient',
                'IGNORE_EXCEPTIONS': env_bool('CACHE_IGNORE_EXCEPTIONS', True),
                # 🚀 Segurança de Elite (Ghost Hardening): Insecure Deserialization
                # Usamos JSON em vez do padrão (Pickle) para evitar execução de código remoto
                # caso o servidor Redis venha a ser comprometido.
                'SERIALIZER': 'django_redis.serializers.json.JSONSerializer',
            },
            'KEY_PREFIX': cache_key_prefix,
        }
        if key_function is not None:
            config['KEY_FUNCTION'] = key_function
        return config

    # 🚀 Performance de Elite (Epic 8): Garante Redis em Produção
    if not is_local_runtime_mode():
         raise ImproperlyConfigured('REDIS_URL obrigatoria para Cache em Producao/Homologacao.')

    config = {
        'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
        'LOCATION': key_prefix_override or build_box_cache_key_prefix('octobox-default'),
    }
    if key_function is not None:
        config['KEY_FUNCTION'] = key_function
    return config
