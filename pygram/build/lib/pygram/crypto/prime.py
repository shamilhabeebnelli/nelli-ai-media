"""Factoring the 64 bit ``pq`` of the key exchange (Pollard's rho, Brent variant)."""
import math
import random


def _is_prime(n: int) -> bool:
    if n < 2:
        return False
    for p in (2, 3, 5, 7, 11, 13, 17, 19, 23, 29, 31, 37):
        if n % p == 0:
            return n == p
    d, s = n - 1, 0
    while d % 2 == 0:
        d //= 2
        s += 1
    for a in (2, 3, 5, 7, 11, 13, 17, 19, 23, 29, 31, 37):
        x = pow(a, d, n)
        if x in (1, n - 1):
            continue
        for _ in range(s - 1):
            x = x * x % n
            if x == n - 1:
                break
        else:
            return False
    return True


def factorize(pq: int) -> tuple[int, int]:
    """Split ``pq`` into primes ``(p, q)`` with ``p < q``."""
    if pq < 4:
        raise ValueError("pq too small")
    if pq % 2 == 0:
        return 2, pq // 2
    while True:
        c = random.randrange(1, pq)
        y, r, q, g = random.randrange(0, pq), 1, 1, 1
        m = 128
        x = ys = 0
        while g == 1:
            x = y
            for _ in range(r):
                y = (y * y + c) % pq
            k = 0
            while k < r and g == 1:
                ys = y
                for _ in range(min(m, r - k)):
                    y = (y * y + c) % pq
                    q = q * abs(x - y) % pq
                g = math.gcd(q, pq)
                k += m
            r *= 2
        if g == pq:
            g = 1
            while g == 1:
                ys = (ys * ys + c) % pq
                g = math.gcd(abs(x - ys), pq)
        if g != pq:
            p, q2 = sorted((g, pq // g))
            if _is_prime(p) and _is_prime(q2):
                return p, q2
