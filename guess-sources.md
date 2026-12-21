# /guess sources

- Rules: character masking and reveal logic adapted from apshuang/nonebot-plugin-guess-song at 1d11511f4ecdd14fc44d203b924615255290c58a (MIT; see guess-engine.LICENSE). https://github.com/apshuang/nonebot-plugin-guess-song/blob/1d11511f4ecdd14fc44d203b924615255290c58a/nonebot_plugin_guess_song/libraries/guess_character.py
- Phigros: song titles and aliases from Catrong/phi-plugin at 157d7cca791aa45580aa0cc990af71021aaac768; normalized and deduplicated, no assets. https://github.com/Catrong/phi-plugin/tree/157d7cca791aa45580aa0cc990af71021aaac768/resources/info
- Arcaea: English and Japanese names from Arcaea-Infinity/ArcaeaSongDatabase at 4cca8e4ad944482ead3de0bd5aefbb0319327579, supplemented with titles through 6.16.0 from the Japanese Arcaea Wiki's title table. https://github.com/Arcaea-Infinity/ArcaeaSongDatabase/blob/4cca8e4ad944482ead3de0bd5aefbb0319327579/arcsong.json and https://wikiwiki.jp/arcaea/%E3%82%BF%E3%82%A4%E3%83%88%E3%83%AB%E9%A0%86

data/guess_catalog.json maps phigros and arcaea to lists of [title, aliases]. The bot reads only this local file.
