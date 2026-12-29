# Canonical setting IDs, shared with the UI at build time. Keep a single ID
# per Windows virtual key so two bindings cannot fire on the same press.
# The keyboard's two Enter keys both report VK_RETURN to GetAsyncKeyState.
VIRTUAL_KEYS = {
    **{f'F{i}': 0x6F + i for i in range(1, 25)},
    **{chr(vk): vk for vk in range(0x41, 0x5B)},
    **{str(i): 0x30 + i for i in range(10)},
    'Mouse1': 0x01, 'Mouse2': 0x02, 'Mouse3': 0x04, 'Mouse4': 0x05, 'Mouse5': 0x06,
    'Escape': 0x1B, 'Tab': 0x09, 'Space': 0x20, 'Backspace': 0x08, 'Enter': 0x0D,
    'Insert': 0x2D, 'Delete': 0x2E, 'Home': 0x24, 'End': 0x23, 'PageUp': 0x21, 'PageDown': 0x22,
    'ArrowLeft': 0x25, 'ArrowUp': 0x26, 'ArrowRight': 0x27, 'ArrowDown': 0x28,
    'ShiftLeft': 0xA0, 'ShiftRight': 0xA1, 'ControlLeft': 0xA2, 'ControlRight': 0xA3,
    'AltLeft': 0xA4, 'AltRight': 0xA5, 'MetaLeft': 0x5B, 'MetaRight': 0x5C,
    'ContextMenu': 0x5D, 'CapsLock': 0x14, 'Pause': 0x13, 'PrintScreen': 0x2C, 'ScrollLock': 0x91,
    'Backquote': 0xC0, 'Minus': 0xBD, 'Equal': 0xBB, 'BracketLeft': 0xDB, 'BracketRight': 0xDD,
    'Backslash': 0xDC, 'Semicolon': 0xBA, 'Quote': 0xDE, 'Comma': 0xBC, 'Period': 0xBE,
    'Slash': 0xBF, 'IntlBackslash': 0xE2,
    **{f'Numpad{i}': 0x60 + i for i in range(10)},
    'NumLock': 0x90, 'NumpadMultiply': 0x6A, 'NumpadAdd': 0x6B, 'NumpadComma': 0x6C,
    'NumpadSubtract': 0x6D, 'NumpadDecimal': 0x6E, 'NumpadDivide': 0x6F, 'Clear': 0x0C,
    'AudioVolumeMute': 0xAD, 'AudioVolumeDown': 0xAE, 'AudioVolumeUp': 0xAF,
    'MediaTrackNext': 0xB0, 'MediaTrackPrevious': 0xB1, 'MediaStop': 0xB2, 'MediaPlayPause': 0xB3,
    'LaunchMail': 0xB4, 'MediaSelect': 0xB5, 'LaunchApp1': 0xB6, 'LaunchApp2': 0xB7,
    'BrowserBack': 0xA6, 'BrowserForward': 0xA7, 'BrowserRefresh': 0xA8, 'BrowserStop': 0xA9,
    'BrowserSearch': 0xAA, 'BrowserFavorites': 0xAB, 'BrowserHome': 0xAC,
}
DEFAULT_KEYS = dict(toggle='F6', mode='F9', esp='F7', far='F8', overlay='Insert',
                    rescan='F5', exit='End')
