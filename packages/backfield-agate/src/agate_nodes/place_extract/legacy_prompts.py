"""Fingerprints of earlier bundled PlaceExtract prompts.

Flows used to save a copy of the bundled prompt when a node was added. A saved copy that matches
one of these earlier versions was never customized, so it resolves to the current bundled prompt
instead. Whenever ``prompts/extract.md`` changes, add the fingerprint of the version it replaces
(``prompt_fingerprint`` in ``agate_nodes.place_extract.prompt_template``).
"""

from __future__ import annotations

LEGACY_PLACE_PROMPT_FINGERPRINTS: frozenset[str] = frozenset(
    {
        "3d457c5cf4dfd602da0e4f3f0e62612e20d131b4417548bda79aff0a97e83da5",  # 4ebd915a
        "e6534e0c504c8ff00bf3e3d8645f93e0d2691a968483ee83dd32fa71a72547cb",  # 2a9c5df1
        "29e707d7b429e95e04fd9a396e33721e0ed56a61a84be233786b1cac28903b49",  # 689cb46d
        "6e6187851879c705a59a55ac1564f9370e1fb54cd05c77b6970ecbf97bf24f32",  # 821587a1
        "ae38df08d2f8edd84c920693aadccf7718fc85cac7fb84f2a61ebc43356b6de5",  # 090b4781
        "e94c38305afdcc3c2b86412434686a8edad7db4a676212d6289a9d060ee82a12",  # 98e60300
        "b3050cefe83411340155426b3d4f2e3957caf378e744c68d09e028d064a5de72",  # fa24f3b1
        "b0d358c6c4b6d8f82acaac983e63af4a5ad20f0950528529eeb7aa790bf426b6",  # e2df2fbc
        "1a25bedf1eeaccb755fa1450b4e5bc29c77e454f3957b3d16750bc085c773717",  # 3312dfdb
        "0aeb852949f39f3f39fe9af498aa4cf7d482aea9d3b9db90fe8d309ca69403d1",  # 52d60de1
        "d578bfd3367db8510a7f1b289754c23e711c50b2a8a9e5e9780ecddd849db41a",  # ee25b69a
        "0fe9a5c78401e7509be8f74a3f68d37360e86e398fe2a3bf5f00ffaf8a413345",  # a7880387
        "61fc60b6083923c2237b0ad9fa9139f8fa669b5eab53f3982a50fc8f04f2ea4a",  # d087ecee
        "b8fe5730610d83b4686dbe861456688191682e447be35090b8269ba24cecef9f",  # 05d62cf8
        "33e05c77c915ad1e1343704b53be97574f1a24e79c4eb2b830b05c707bc40f08",  # f9b75db1
        "5b753976b295a1f34977551b149eb45b6dc2fa24280a9213008f35c25baa70af",  # cd22b169
        "e28e0e225f3419dcc93598064d01ac709f97d7d1903f0389426af54467091fdd",  # 0243cd4e
        "1439285257420d9efa4d3f6db5d3ad3be31e3ec16f48c7cca5647cee4724647b",  # 07f295e7
        "7a2f7e7b3a4e5113533cb807f1a2fc80451ee97b94711677dd6cc444ff23aa9e",  # d447e241
        "ddc3968b9b2264877bc42d682c3b3249d91e65f215bc4308b9fcd380a9815641",  # 956120bb
        "3612b82e29a4962934481746442be50178199f121630670e771b604bc625c6ee",  # e0a46cc7
    }
)
