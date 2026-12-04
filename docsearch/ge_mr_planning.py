"""Read the section- and table-scoped SIGNA Pioneer preinstallation specifications."""
import re
from decimal import Decimal


def matches_manual(pages, model):
    cover = pages[0][1] if pages else ""
    return (
        re.fullmatch(r"SIGNA\s*™?\s+Pioneer(?:\s+3(?:\.0)?\s*T)?", model.strip(), re.I)
        and re.search(r"SIGNA\s*™?\s+Pioneer\s+3\.0T", cover, re.I)
        and "Preinstallation Manual" in cover
    )


def combined(entries):
    return "; ".join(entries)


def profile_rows(pages):
    """Group extracted values by the physical PDF page that contains their evidence."""
    rows = {}
    by_page = {page: text for page, text, _ in pages}
    for page, raw, method in pages:
        # These rules rely on embedded table columns and section names, including the
        # manual's footer. A failed or scanned table is left to review.
        if method != "embedded" or not re.search(
            rf"SIGNA\s*™?\s+Pioneer\s+3\.0T[ \t]+{page}/\d+\s*$", raw, re.I,
        ):
            continue

        def emit(label, value, evidence, *, relation=None, continuation=None):
            rows.setdefault(page, []).append((label, value, evidence, relation, continuation))

        def find(pattern, text=None, flags=re.I):
            return re.search(pattern, raw if text is None else text, flags)

        def cells(pattern, text=None):
            return re.findall(pattern, raw if text is None else text, re.I | re.M)

        def excerpts(pattern, text=None):
            return "\n".join(hit[0] for hit in re.finditer(pattern, raw if text is None else text, re.I | re.M))

        def simple(label, pattern, prefix="", suffix=""):
            hit = find(pattern)
            if hit:
                emit(label, prefix + " ".join(hit[1].split()) + suffix, hit[0])

        if find(r"Table 2-9 Facility Power Requirements"):
            supply = cells(
                r"^[^\n]*?\b(\d{3}) VAC[ \t]+((?:[56]0\s*±\s*\d+(?:\.\d+)?\s*Hz(?:,\s*)?)+)[ \t]*$"
            )
            if supply and find(r"At Main Disconnect"):
                source = "\n".join(line for line in raw.splitlines() if any(
                    f"{volt} VAC" in line and freq in line for volt, freq in supply))
                emit("AC (Alternating Current)", "Yes — AC supply at the main disconnect panel", source)
                emit("Multiple voltage options", combined(f"{volt} V" for volt, _ in supply), source,
                     relation="alternative")
                frequency = combined(
                    f"At {volt} V: {nominal} Hz ± {delta} Hz"
                    for volt, freq in supply for nominal, delta in re.findall(r"(\d+)\s*±\s*([\d.]+)", freq)
                )
                emit("Frequency value(s) with tolerance", frequency, source, relation="alternative")
                if any("50" in freq and "60" in freq for _, freq in supply):
                    emit("Dual frequency", "Available at the input voltages whose table rows specify both 50 and 60 Hz",
                         source)
            simple("Voltage value(s) with tolerance",
                   r"Daily Voltage Varia-\s+Customer to provide ([^\n]+?) under\s+tion\s+all line and load conditions",
                   suffix=" under all line and load conditions")
            wye = find(r"A 3 phase solidly grounded WYE with Ground[^\n]+")
            delta = find(r"A 3 phase floating DELTA with Ground \(3 Wire \+ Ground\)\. Do not\s+"
                         r"connect a corner grounded DELTA source\.")
            if wye and delta:
                emit("Three Phase", " ".join(f"{wye[0]} or {delta[0]}".split()), wye[0] + "\n" + delta[0])
            simple("Maximum phase voltage imbalance",
                   r"lowest phase line-to-line voltage must not exceed ([\d.]+%)", "<= ")
            simple("Maximum harmonic distortion", r"Recommended THD-V of less than ([\d.]+%)",
                   "< ", " THD-V (recommended)")
            monitor = find(r"Magnet Monitor[^\n]+Power at the outlet must be continuously[ \t]*\n[^\n]*?available\.")
            if monitor:
                emit("Always-on outlet required",
                     "Yes — power at the Magnet Monitor outlet must be continuously available.", monitor[0])
        if find(r"General Electrical Requirements") and find(r"Facility Power Requirements"):
            simple("Grounding required", r"(All feeder circuits require dedicated ground wires)", "Yes — ")

        if find(r"Table 2-10 System Power Demand"):
            continuous = find(r"Total system Continuous Power[ \t]+(\d+(?:\.\d+)?)")
            peak = find(r"Total System (\d+) Millisecond Power[ \t]+(\d+(?:\.\d+)?)")
            if continuous:
                emit("Value in VA, W, or kVA", f"{continuous[1]} kVA continuous total", continuous[0])
            if peak:
                emit("Peak operating load", f"{peak[2]} kVA total for {peak[1]} ms", peak[0])
            if continuous and peak:
                emit("Peak vs. continuous", f"{continuous[1]} kVA continuous; {peak[2]} kVA for {peak[1]} ms",
                     continuous[0] + " | " + peak[0])
            current_header = r"Table 2-11 Required Current per Input voltage setting"
            _, marker, table = raw.partition("Table 2-11 Required Current per Input voltage setting")
            if marker:
                current_row = r"^[ \t]+(\d{3})[ \t]{2,}(\d{2,3})[ \t]*$"
                currents = cells(current_row, table)
                following = by_page.get(page + 1, "")
                continuation = find(current_header + r" \(Table continued\)(.*?)(?=\n\s*\d+\.\d+\.\d+ |\Z)",
                                    following, re.I | re.S)
                more = cells(current_row, continuation[1]) if continuation else []
                currents += more
                if currents:
                    value = combined(f"{volts} V: {amps} A" for volts, amps in currents)
                    source = excerpts(current_row, table)
                    if more:
                        source += "\n" + excerpts(current_row, continuation[1])
                    emit("Circuit amperage required", value, source, relation="alternative",
                         continuation=page + 1 if more else None)

        if find(r"GE HealthCare MDP consists of the following"):
            breakers = cells(r"^\s*• (A 3-pole \d+A [^\n]+)", raw)
            if breakers:
                emit("Circuit breaker requirements",
                     "GE HealthCare-supplied main disconnect panel (M70022MB or M70022MC):\n" + "\n".join(breakers),
                     "\n".join(breakers))

        conductor_tables = cells(
            r"Table 2-1[34] GE HealthCare Supplied MDP - Range of Standard stranded Conductors Accepted for\s+"
            r"(M70022M[BC])\s+([\s\S]*?)(?=\n\s*Table 2-|\n\s*2\.10\.3 )"
        )
        if len(conductor_tables) == 2:
            conductors = []
            for panel, table in conductor_tables:
                entries = []
                for line in table.splitlines():
                    columns = re.split(r"\s{2,}", line.strip())
                    if columns[0] in tuple("ABCDEF") and len(columns) in (3, 5):
                        terminal, phase, phase_awg, *ground = columns
                        description = f"Terminal {terminal}: phase {phase} mm² ({phase_awg} AWG/kcmil)"
                        if ground:
                            description += f", ground {ground[0]} mm² ({ground[1]} AWG/kcmil)"
                        entries.append(description)
                if len(entries) == 6:
                    conductors.append(f"{panel} accepted stranded-conductor sizes:\n" + "\n".join(entries))
            if len(conductors) == 2:
                emit("Cable gauge/size", "\n".join(conductors),
                     "\n".join(f"{panel}\n{table}" for panel, table in conductor_tables))

        if find(r"Emergency Power Backup Specifications \(Optional\)"):
            simple("Emergency power required",
                   r"(facility backup power is recommended for continuous operation of the cryocooler\s+compressor and Magnet Monitor)",
                   "Recommended, optional — ")
            simple("Startup surge (if applicable)",
                   r"Starting current[ \t]+([^\n]+)",
                   "Cryocooler compressor on emergency power: ")

        if find(r"Table 2-7 Facility Liquid Coolant Requirements"):
            simple("Equipment cooling water required",
                   r"(A continuous supply of facility liquid coolant to the Integrated Cooling\s+Cabinet \(ICC\) is required at all times)",
                   "Yes — ")
            simple("Connection point location",
                   r"facility must provide an uninterrupted supply of liquid coolant to the Integrated Cooling\s+(Cabinet \(ICC\))",
                   "Integrated Cooling ")
            simple("Plumbed (direct connection)",
                   r"(The facility must provide pipe/hose, filter, and connectors to the ICC)", "Yes — ")
            simple("Continuous vs. intermittent", r"Availability[ \t]{2,}(Continuous)")
            flow = {}
            for kind, liters in cells(r"^[ \t]+(Minimum|Maximum|Nominal) Flow[ \t]{2,}([\d.]+) L/min"):
                flow[kind.lower()] = liters
            if flow.keys() >= {"minimum", "maximum", "nominal"}:
                value = f"{flow['minimum']} to {flow['maximum']} L/min (nominal {flow['nominal']} L/min)"
                evidence = excerpts(r"^[ \t]+(?:Minimum|Maximum|Nominal) Flow[ \t]{2,}[^\n]+")
                for label in ("Flow rate (L/min or GPM)", "Flow rate required (L/min or GPM)"):
                    emit(label, value, evidence)
            for label in ("Maximum inlet pressure", "Maximum pressure (PSI or bar)"):
                simple(label, r"Maximum Inlet Pressure to ICC[ \t]+([\d.]+ bar)", "<= ")
            simple("Glycol content", r"Antifreeze[ \t]+([^\n]+)")
            for label in ("Inlet temperature range", "Water temperature range"):
                simple(label, r"Inlet Temperature[ \t]+([\d.]+ to [\d.]+)\s*°C", suffix=" °C at ICC inlet")
        if find(r"Table 2-8 Facility Water Quality Requirements"):
            simple("pH range", r"pH Value[ \t]+([^\n]+)")
            simple("Electrical conductivity", r"Electrical Conductivity[ \t]+([^\n]+)",
                   suffix=" (the manual does not specify a measurement temperature)")
            particle = find(r"Particle Size[ \t]+(<\s*([\d.]+) micron) \(with field changeable filter\)")
            if particle:
                equivalent = Decimal(particle[2]) / 1000
                value = f"< {equivalent:f} mm ({particle[2]} µm) with field-changeable filter"
                emit("Particulate matter size limit", value, particle[0])
                emit("Filtered water", "Yes — field-changeable filter for the stated particle size", particle[0])
        if find(r"MR System Water Cooling Block Diagram") and find(r"Facility Chilled Water"):
            filter_spec = find(r"Filter \(([\d.]+) micron\) -\s+Customer Supplied")
            if filter_spec:
                emit("Pre-filtration required", "Yes — customer-supplied facility chilled-water filter", filter_spec[0])
                millimeters = Decimal(filter_spec[1]) / 1000
                emit("Filter micron rating", f"{millimeters:f} mm ({filter_spec[1]} µm) nominal filter rating", filter_spec[0])

        if find(r"Table 2-4 Room Temperature and Humidity Requirements"):
            altitude = find(r"Maximum ambient temperature is derated by "
                            r"([\d.]+\s*°C) per ([\d.]+ m) above ([\d.]+ m) \(not to exceed ([\d.]+ m)\)")
            derating = ""
            if altitude:
                derating = f"Reduce the equipment-room maximum by {altitude[1]} per {altitude[2]} above {altitude[3]}"
                emit("Maximum altitude", f"<= {altitude[4]} ({derating})", altitude[0])
            gradient = find(r"Operating temperature gradient limits shall be between "
                            r"-([\d.]+)°C/Hr[^\n]+? and ([\d.]+)°C/Hr[^\n]+?when averaged over\s+1 hour\.")
            room = cells(r"^[ \t]+(Equipment Room \(at|Magnet Room|Operator Room)[ \t]+(\d+-\d+)\s+\([^\n]*?\)\d*[ \t]+[\d.]+\s+\([^\n]*?\)[ \t]+(\d+-\d+)")
            if len(room) == 3:
                scopes = [label.replace("Equipment Room (at", "Equipment Room at equipment inlet") for label, _, _ in room]
                evidence = excerpts(r"^[ \t]+(?:Equipment Room \(at|Magnet Room|Operator Room)[ \t]+\d+-\d+[^\n]+")
                for label, column, unit in (
                    ("Operating range (min-max in °C", 1, " °C"), ("Operating range (min-max in % RH", 2, "% RH"),
                ):
                    values = [f"{scope}: {entry[column]}{unit}" for scope, entry in zip(scopes, room)]
                    source = evidence
                    if column == 1 and gradient:
                        change_limit = f"permitted change -{gradient[1]} to +{gradient[2]} °C/hour averaged over one hour"
                        values = [f"{value} ({change_limit})" for value in values]
                        source += "\n" + gradient[0]
                    if column == 1 and altitude:
                        values[0] += f" ({derating})"
                        source += "\n" + altitude[0]
                    emit(label, combined(values), source, relation="zone")
        if find(r"Table 2-5 System Heat Output for Air Cooling"):
            block = find(r"Table 2-5 System Heat Output for Air Cooling(.*?)Table 2-6", flags=re.I | re.S)
            if block:
                components = (
                    ("Magnet and patient table", r"Magnet \(MAG\) and"),
                    ("Main disconnect panel", r"Main Disconnect"),
                    ("Integrated system cabinet", r"Integrated System"),
                    ("Cryocooler compressor", r"Cryocooler Com-"),
                    ("Magnet monitor", r"Magnet Monitor"),
                )
                heat = []
                for name, label_pattern in components:
                    hit = find(rf"^[ \t]+{label_pattern}[ \t]+(\d+)\*?[ \t]+(\d+)\*?[ \t]+(\d+)\*?",
                               block[1], re.I | re.M)
                    if hit:
                        heat.append((name, *hit.groups()))
                icc = find(r"Integrated Cooling[ \t]+(\d+)[ \t]+(\d+)\*?\n[ \t]+Cabinet \(ICC\)[ \t]+(\d+)\*",
                           block[1])
                if icc:
                    heat.append(("Integrated cooling cabinet", *icc.groups()))
                if len(heat) == 6:
                    value = "\n".join(f"{name}: {peak} W maximum, {avg} W average, {idle} W idle"
                                      for name, peak, avg, idle in heat)
                    source = block[0].removesuffix("Table 2-6")
                    workspace = find(r"Operator Workspace[ \t]+(\d+)[ \t]*\n[ \t]+equipment \(OW\)", block[1])
                    if workspace:
                        value += f"\nOperator workspace (control room): {workspace[1]} W"
                    panel = find(r"\(PP\) for remote \(Off[^\n]*\n[^\n]*?[ \t]+0[ \t]+0[ \t]+0[ \t]+0\s*\n", block[1])
                    if panel:
                        value += "\nRemote-siting penetration panel: 0 W in the magnet and equipment rooms"
                    mre = find(r"Table 2-6 System Options Heat Output for Air Cooling[\s\S]*?"
                               r"MR Elastography[ \t]+(\d+)[ \t]+\([\d,]+\)")
                    if mre:
                        value += f"\nOptional MR elastography (equipment room): {mre[1]} W"
                        source += "\n" + mre[0]
                    if find(r"Average value is calculated using Standby mode", block[1]):
                        value += "\nFor ISC and ICC, average is Standby mode and idle is Night Mode (Power Off Mode)."
                    emit("Per-component heat loads", value, source)
        if find(r"Temperature and Humidity Storage Requirements"):
            storage = cells(r"^[ \t]+(Electronic Cabinets|Magnet Assembly|Surface Coil)[ \t]+(-?\d+\s+—\s+-?\d+)\s+\([^\n]+?\)[ \t]+[\d.]+\s+\([^\n]*?\)[ \t]+(\d+\s+—\s+\d+)")
            if len(storage) == 3:
                evidence = excerpts(r"^[ \t]+(?:Electronic Cabinets|Magnet Assembly|Surface Coil)[ \t]+-?\d+[^\n]+")
                for label, column, unit in (
                    ("Storage/transport temperature range", 1, " °C"), ("Storage/transport humidity range", 2, "% RH (non-condensing)"),
                ):
                    values = "\n".join(f"{row[0]}: {row[column].replace(' — ', ' to ')}{unit}" for row in storage)
                    emit(label, values, evidence)
                emit("Condensing vs. non-condensing", "Non-condensing for storage humidity", "Relative % (Non-condensing)")

        if find(r"Table 2-1 Room Dimensions to Satisfy Minimum Service Area Requirements"):
            room_sizes = cells(
                r"^[ \t]+(Standard|Remote)[ \t]+\d+ x[ \t]+[\d.]+[ \t]+(\d+)[ \t]+\d+ x[ \t]+[\d.]+[ \t]+(\d+)[ \t]+\d+ x[ \t]+[\d.]+[ \t]+([\d.]+)"
            )
            if len(room_sizes) == 2:
                evidence = excerpts(r"^[ \t]+(?:Standard|Remote)[ \t]+\d+ x[^\n]+")
                emit("Total floor space required",
                     combined(f"{plan} siting: >= {area} m² minimum service area" for plan, _, _, area in room_sizes),
                     evidence, relation="alternative")
                if room_sizes[0][2] == room_sizes[1][2]:
                    value = combined([f"Magnet room: >= {room_sizes[0][2]} mm", *(
                        f"Equipment room ({plan.lower()} siting): >= {eq} mm" for plan, eq, _, _ in room_sizes)])
                    emit("Minimum ceiling height required", value, evidence, relation="zone")
        if find(r"Magnet \(MAG\) Assembly Specifications"):
            magnets = cells(r"(\w+) Magnet weight, with cryogens at maximum capacity: ([\d,.]+ kg)")
            if len(magnets) == 2:
                value = combined(f"{model} magnet with cryogens at maximum capacity: {weight}" for model, weight in magnets)
                evidence = excerpts(r"^.*\b\w+ Magnet weight, with cryogens at maximum capacity: [^\n]+")
                emit("Weight (kg or lbs)", value, evidence, relation="alternative")
                emit("Configuration variants affecting weight", value, evidence, relation="alternative")

        if find(r"Magnet Room Introduction"):
            simple("RF shielding required", r"(The RF shielded room is critical to the correct MR System operation)", "Yes — ")
            simple("Magnetic shielding required",
                   r"(site survey is required to determine magnet shield requirements \(not all sites require magnetic\s+shielding\))",
                   "Site-dependent — ")
        if find(r"Vibration can affect MR image quality"):
            simple("Vibration-sensitive device", r"(vibration can affect MR image quality)", "Yes — ")
        if find(r"MR System Seismic Requirements"):
            simple("Seismic restraint required", r"(The customer is responsible for seismic anchoring of GE HealthCare components)",
                   "Where applicable — ")
        if find(r"Finished Room Requirements"):
            level = find(r"Magnet, Enclosure, and Patient Table areas must be flat and level within ([\d.]+ mm)[\s\S]{0,200}?Area on page \d+\.")
            if level:
                emit("Floor leveling required", "Yes — magnet, enclosure and patient table areas", level[0])
                emit("Leveling tolerance", f"<= {level[1]} in the shaded area with the magnet in place", level[0])
            simple("In-room visual coverage required", r"(IEC requires the patient, while in the bore, be in full view of the operator)", "Yes — ")
        if find(r"InSite RSvP Connectivity Requirements"):
            simple("Cable type specifications", r"The cable must be (Cat \d+ or better)", suffix=" for InSite RSvP")
            simple("Ethernet required", r"(The customer shall provide a physical connection or a route to an existing enterprise LAN)",
                   "Yes for InSite RSvP — ")
    return rows
