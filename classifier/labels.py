"""Text labels and short descriptions for each plate.

Texts are written left to right, in the order the parts appear on the plate.
"""
from render import CLASSES, parse

TEXT_FR = {
    1: "{0} TU {1}",
    2: "{0} TU {1}",
    3: "{0} RS",
    4: "{0} Garde Nationale",
    5: "Police {0}",
    6: "{0}-{1}",
}

DESCRIPTIONS = {
    1: ("Tunisian rental car license plate: white characters on a blue background "
        "with a silver border. Left to right: series {0}, the Arabic word تونس "
        "(Tunisia, TU) and registration number {1}."),
    2: ("Tunisian standard license plate: white characters on a black background "
        "with a silver border. Left to right: series {0}, the Arabic word تونس "
        "(Tunisia, TU) and registration number {1}."),
    3: ("Tunisian RS (régime suspensif) license plate: white characters on a black "
        "background with a silver border. Left to right: number {0} and the Arabic "
        "letters ن ت (RS)."),
    4: ("Tunisian National Guard (Garde Nationale) license plate: black characters "
        "on a white background with a black border. Left to right: number {0}, the "
        "Arabic words الحرس الوطني (National Guard) and a red panel with the "
        "Tunisian flag."),
    5: ("Tunisian police license plate: black characters on a light grey "
        "background. Left to right: the Arabic word شرطة (Police) and number {0}."),
    6: ("Tunisian government (official) license plate: red characters on a white "
        "background with a red border. Left to right: ministry code {0}, a dash and "
        "number {1}."),
}


def make_labels(cls, number):
    """Return (text_ar, text_fr, description) for one plate."""
    parts = parse(cls, number)
    return (CLASSES[cls]["text"].format(*parts),
            TEXT_FR[cls].format(*parts),
            DESCRIPTIONS[cls].format(*parts))
