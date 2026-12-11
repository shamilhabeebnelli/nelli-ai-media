from setuptools import setup

setup(
    name="pygram",
    version="0.1.0",
    description="Unofficial Telegram MTProto client library for Python (Py-Gram)",
    author="Shamil Habeeb Nelli",
    python_requires=">=3.9",
    packages=[
        "pygram",
        "pygram.connection",
        "pygram.crypto",
        "pygram.raw",
        "pygram.secret",
        "pygram.session",
        "pygram.storage",
    ],
    package_dir={"pygram": "."},
    package_data={"pygram.raw": ["schema.tl"]},
    zip_safe=False,
)
