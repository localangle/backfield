"""Fingerprints of earlier bundled OrganizationExtract prompts.

Flows used to save a copy of the bundled prompt when a node was added. A saved copy that matches
one of these earlier versions was never customized, so it resolves to the current bundled prompt
instead. Whenever ``prompts/extract.md`` changes, add the fingerprint of the version it replaces
(``prompt_fingerprint`` in ``agate_nodes.place_extract.prompt_template``).
"""

from __future__ import annotations

LEGACY_ORGANIZATION_PROMPT_FINGERPRINTS: frozenset[str] = frozenset(
    {
        "df16b55ccb81e53d390c2644ed17bc75d0218583100334bc717a17a0cfac01c5",  # 01fc894b
        "69118ec02838bf71896331ec2b8b3d3409f6acae7c02bb599edcdbcf0422f397",  # 2b6f3eaa
        "dfbc0ec2b1fd6f62018c17b46f2c59b5cecc9e1384add638c542643d5d4c9019",  # 09a8d8d0
        "1f86ab140d3569a3e4610ef409036ee4e6000dade0a6fd72876600dd1e30ab97",  # dbc1c745
        "ed938a76e47387b62d34eb353b1478871be1bf831a6ecbed7f1f4446a9da8ecd",  # 335c9702
        "c5327b4fca9f1c1916e3235bc8294a65ba60b38ace9104729006ba848394859c",  # a7880387
        "915f42e0660f03325d1760672b4cf201711a6f386bf0f018d9c7ccf5e0dfd474",  # ee25b69a
        "bc1c73c2b03bea3ea937427cdbd37103f981fbdf0fda7fdc07b313daba92ba20",  # 774ff17a
        "d070794d76035a63751da132bdc5b1b034505bdb66738e4cdc7f59d0130116b3",  # b9f3d856
        "6490fff146f0ea599d3c2a892f42c4dfa382f4bf723ba389f134a9f8c5bdd9bc",  # 3c892cb3
        "f73ec87b5be944caf5faaf730bfada11541d71bdc2ae059a429fea707f386b61",  # a507aa4c
        "dd12a4dc5a5b2418cb0af490f94d54666abf1612c731b0be5cb3000a8adf54b6",  # 25eff676
        "56e7a2616a58ab39130568b954e58014823b165efb9efd225cf41d7e7aa70011",  # 0e57f6ae
        "5dc7215fee2618a28848d07ae2af47d46657aa0cd95d6cc59650ba6433b8f997",  # 81e1918b
        "fe2bb7a4aecc262b2af5058700066e37947b416eb4dd53c6351856e7cb5700d9",  # 4ebd915a
        "43d3add365f57e3320dc98f54b43bc9cc82a49fc81bf70256df7b47ef80be25f",  # 736bedad
        "b410226d65efb4cf0d7f1710373ad188c4ec76410b957bb7d874772c9b41fc08",  # 8fa4c5aa
        "10473a1c13e2cabbe72b6d7acca67697857d76101ec0313abecce33dc941e113",  # 7192e5df
    }
)
