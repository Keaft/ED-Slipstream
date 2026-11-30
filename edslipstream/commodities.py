"""Every tradeable commodity in Elite Dangerous, by its in-game name, for the carrier calculator's drop-downs.
(Commodities you have seen in a market are added to this list too, so a new one in a later game update still shows up.)"""
from __future__ import annotations

COMMODITIES = """
Advanced Catalysts|CMM Composite|Agri-Medicines|Algae|Alexandrite|Aluminium|Animal Meat|Animal Monitors|Antimatter Containment Unit|Aquaponic Systems
Articulation Motors|Atmospheric Processors|Auto-Fabricators|Basic Medicines|Battle Weapons|Bauxite|Beer|Benitoite|Bertrandite|Beryllium
Bioreducing Lichen|Biowaste|Bismuth|Black Box|Bootleg Liquor|Bromellite|Building Fabricators|Ceramic Composites|Chemical Waste|Clothing
Cobalt|Coffee|Coltan|Combat Stabilisers|Computer Components|Conductive Fabrics|Consumer Technology|Copper|Crop Harvesters|Cryolite
Diplomatic Bag|Domestic Appliances|Emergency Power Cells|Evacuation Shelter|Explosives|Exhaust Manifold|Fish|Food Cartridges
Fruit and Vegetables|Gallite|Gallium|Geological Equipment|Gold|Goslarite|Grain|Grandidierite|H.E. Suits|Hafnium 178|Hardware Diagnostic Sensor
Heatsink Interlink|HN Shock Mount|Hydrogen Fuel|Hydrogen Peroxide|Imperial Slaves|Indite|Indium|Insulating Membrane|Ion Distributor
Jadeite|Land Enrichment Systems|Landmines|Lanthanum|Leather|Lepidolite|Liquid Oxygen|Liquor|Lithium|Lithium Hydroxide
Low Temperature Diamonds|Magnetic Emitter Coil|Marine Equipment|Medical Diagnostic Equipment|Meta-Alloys|Methane Clathrate
Methanol Monohydrate Crystals|Micro Controllers|Micro-weave Cooling Hoses|Microbial Furnaces|Military Grade Fabrics|Military Intelligence
Mineral Extractors|Mineral Oil|Modular Terminals|Moissanite|Monazite|Musgravite|Muon Imager|Nanomedicines|Natural Fabrics|Neofabric Insulation
Nerve Agents|Non-Lethal Weapons|Occupied Escape Pod|Osmium|Painite|Palladium|Performance Enhancers|Personal Effects|Personal Weapons
Pesticides|Platinum|Polymers|Power Converter|Power Generators|Power Transfer Bus|Praseodymium|Progenitor Cells|Pyrophyllite
Radiation Baffle|Reactive Armour|Reinforced Mounting Plate|Resonating Separators|Rhodplumsite|Robotics|Rutile|Samarium|Scrap
Semiconductors|Serendibite|Silver|Skimmer Components|Slaves|Structural Regulators|Superconductors|Surface Stabilisers|Survival Equipment
Synthetic Fabrics|Synthetic Meat|Synthetic Reagents|Taaffeite|Tantalum|Tea|Telemetry Suite|Thallium|Thermal Cooling Units|Thorium|Titanium
Tobacco|Toxic Waste|Tritium|Uraninite|Uranium|Void Opals|Water|Water Purifiers|Wine
""".replace("\n", "|").strip("|").split("|")


# The goods that are commonly hauled in bulk (metals and minerals, the manufactured goods nearly every economy trades, and fuel).
# The calculator's drop-downs, the best-trades list and the prices kept from EDDN are limited to these, to keep things simple.
COMMON = """
Advanced Catalysts|Aluminium|Bauxite|Bertrandite|Beryllium|Building Fabricators|CMM Composite|Ceramic Composites|Cobalt|Computer Components
Copper|Gallium|Gold|Hydrogen Fuel|Indium|Insulating Membrane|Lithium|Liquid Oxygen|Low Temperature Diamonds|Meta-Alloys|Painite|Palladium
Performance Enhancers|Platinum|Polymers|Power Generators|Robotics|Semiconductors|Silver|Superconductors|Survival Equipment|Tantalum
Thermal Cooling Units|Titanium|Tritium|Uranium|Void Opals|Water
""".replace("\n", "|").strip("|").split("|")


def names(extra=()) -> list[str]:
    """The list for a drop-down: the commonly traded goods (plus any others asked for)."""
    return sorted({c for c in COMMON if c} | {s for s in extra if s}, key=str.lower)
