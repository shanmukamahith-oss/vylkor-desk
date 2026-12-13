"""Canonical service categories and non-invasive first-contact diagnostic questions."""

# Canonical name, familiar names, opening observation and safe customer check.
CATEGORIES = {
    "AC": (("ac", "a/c", "air conditioner", "split ac", "window ac"), "Is the indoor unit on, and does its display show an error code?", "Check that the remote is in Cool mode and the set temperature is below the room temperature."),
    "refrigerator": (("fridge", "refrigerator"), "Is the interior light on? Are both compartments affected?", "Check that the door closes fully and the vents inside are clear."),
    "television": (("tv", "television", "led tv", "oled tv", "smart tv"), "Is the standby light on? Do you hear sound or see the menu?", "Use the remote to display the TV menu and select the input for your connected device."),
    "washing machine": (("washer", "washing machine"), "Which cycle stops, and is a code or door-lock light showing?", "Check that the door is fully closed, then select the intended cycle. Keep the door lock intact."),
    "microwave": (("microwave", "convection oven", "oven"), "Does the display light up? Does it show a door or lock message?", "Check the door is closed and the time and mode are selected. Leave the enclosure intact."),
    "water purifier": (("water purifier", "ro purifier", "uv purifier", "ro unit"), "Is an indicator flashing, and is the cold-water supply available?", "Check the indicator against the user guide and confirm the external water supply is available."),
    "water heater": (("water heater", "geyser"), "Is an error code visible, and does water flow normally?", "Read the temperature setting and any error code from the normal user controls."),
    "kitchen chimney and hob": (("kitchen chimney", "chimney", "hob", "cooktop"), "Is the problem with the extraction fan or the hob controls? Is there an unusual smell?", "Read the indicator and check the normal fan setting. Leave gas fittings and internal parts untouched."),
    "dishwasher": (("dishwasher",), "Which cycle stops? Does the panel show a code or door warning?", "Check that the racks let the door close fully and that the intended cycle is selected."),
    "air cooler and fans": (("air cooler", "ceiling fan", "exhaust fan", "fan", "fans", "coolers & fans", "coolers and fans", "ఫ్యాన్", "ఫ్యాను", "పంకా"), "Which user control is selected, and do you hear unusual noise?", "Check the speed or mode on the normal external controls. Keep clear of the blades."),
    "inverter and UPS": (("inverter", "ups", "stabilizer", "stabiliser"), "Which status light or error code is showing?", "Read the display and note the alarm pattern. Leave batteries, terminals and covers untouched."),
    "motors and water pumps": (("water pump", "pump", "motor", "general appliance", "general repair"), "What model is it, and what do the external controls or indicators show?", "Read any externally visible fault indicator. Keep guards in place and leave wiring and moving parts to a specialist."),
}

APPLIANCE_ALIASES = {alias.casefold(): canonical for canonical, (aliases, _, _) in CATEGORIES.items()
                     for alias in (canonical, *aliases)}
