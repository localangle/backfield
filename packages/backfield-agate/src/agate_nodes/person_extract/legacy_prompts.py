"""Fingerprints of earlier bundled PersonExtract prompts.

Flows used to save a copy of the bundled prompt when a node was added. A saved copy that matches
one of these earlier versions was never customized, so it resolves to the current bundled prompt
instead. Whenever ``prompts/extract.md`` changes, add the fingerprint of the version it replaces
(``prompt_fingerprint`` in ``agate_nodes.place_extract.prompt_template``).
"""

from __future__ import annotations

LEGACY_PERSON_PROMPT_FINGERPRINTS: frozenset[str] = frozenset(
    {
        "f32c0b9b6f5822cad99f0d4968954b641e51506293e1144fed7b378936c6286e",  # 4f1a7303
        "966dbe11a45cf7374acc25db5697ce199b0ec84576c2311658bc46e7d62b39ef",  # 9bba11e3
        "6535df290233e994ba9144b222e52c21937f5e0d58c7c5c94b4a674bac1567ed",  # 0d227c10
        "421e95feb191d9852004792f184884ffc97269ddf5b26e2c78a89ae57ae2b4c5",  # c34239d6
        "a72f09b07d98f286ccae951b3e433c547f5371b1a2e344f498a8592defa3344a",  # cd0a3d43
        "20a003537aee4500f5720adb4e6cba796e486d756fbee6f7359cc40d6b9da978",  # b766bff3
        "1480e4782d66e41ecff49cdc77cc3bfe8850cd690d7ebe78a59ff96bdc208e40",  # 335c9702
        "fc50024c5e01e0167c39c8f882e9d83ed1c8a34378586cf1de7a7f3a5662bd42",  # 74d67de5
        "6574dcbd0667b589c7b4de2c21540f35caf2320835e8d5a82a60ee879bd54a96",  # d7fe0e7f
        "81aa094e5f28a903f6acbf185e7d44b9c3d632966d497dcbe80d20de6d373d1e",  # ee25b69a
        "96a493100568bbb7300b4aeb2ef1eb8b65ee1cd21e790b7705fc31f9d2ddd120",  # 485c3485
        "e5b72e4a0b1916e142a075405a7944a2b5ce8d9e0a7ba2fc614fef2ee6adb401",  # a507aa4c
        "3dbf11c9cda1d5fca05abbae310797e879040e443bc1b69c26e64025b687f9ee",  # e1aaaed3
        "30fc3a5117a78554c2f61e87b68739b1e8634626396f1d1fb3cf2713a6d0755d",  # 553515c8
        "b9df92ee5244ff2b0e51631cbfcc5e314e04b1792ccdf207daa2efa1edff121c",  # 7386f6b1
        "a03257b850a22310d4ef3a7b3f798062e578476928813db27261737f0c3a0c72",  # 090b4781
        "e2eaf44fad9653684cf8cf2c7c272c5b9180d2b2fb9f0f971987375e5ec03edb",  # 81e1918b
        "8890e904637f521eeef74ccdfdc75fad3fa178a880da1ea157422002f6e5b40a",  # 736bedad
        "25cf6f72b6e4893fdb41931f97e00d3bd9ca3d9ac6ddd551d806ca16275665d6",  # f7f68bd5
        "26ad27f506cc806c4e733fcf6d438c41cbe88cc08ca0f8fdd402867dc5584197",  # 8fa4c5aa
        "4458fdf2c1ebce4d9b19008cdc037d856554fe0146bc82b20f8f54f572e52890",  # be06ea30
        "dc1e729cb31fed240a54707d73eb802def6f74a4ddf2fadb813b0747524fef21",  # 3cbec274
        "2928b6864f16e2962c7dd54ec6af6944e153457354f6ec1f44fedd93a107612c",  # 7192e5df
    }
)
