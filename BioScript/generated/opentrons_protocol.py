# =====================================================================
# Opentrons OT-2 Protocol Script
# Automatically compiled by BioScript Physical Backend
# =====================================================================
from opentrons import protocol_api

metadata = {
    'protocolName': 'BioScript Automated Genomic Protocol',
    'author': 'BioScript Compiler (Physical Backend)',
    'description': 'Executes BioScript liquid handling, transcription, and translation reactions',
    'apiLevel': '2.14'
}

def run(protocol: protocol_api.ProtocolContext):
    # Labware setup
    reaction_plate = protocol.load_labware('corning_96_wellplate_360ul_flat', 1)
    reagent_rack   = protocol.load_labware('opentrons_24_tuberack_generic_2ml_screwcap', 2)
    tip_rack       = protocol.load_labware('opentrons_96_tiprack_300ul', 3)
    optical_plate  = protocol.load_labware('corning_96_wellplate_360ul_flat', 4)
    thermocycler   = protocol.load_module('thermocyclerModuleV1')
    p300           = protocol.load_instrument('p300_single_gen2', 'left', tip_racks=[tip_rack])

    protocol.comment('--- Starting BioScript Automated Protocol ---')

    # Step 1: ALIQUOT_STOCK - Aliquot 20 uL of synthesized template 'dna' (9 bp) into Well A1

    # Step 2: PICK_UP_TIP - 
    p300.pick_up_tip()

    # Step 3: TRANSFER - Transfer 10 uL DNA template 'dna' (Well A1) to transcription Well A2
    p300.aspirate(10.0, reaction_plate['A1'])
    p300.dispense(10.0, reaction_plate['A2'])

    # Step 4: DROP_TIP - 
    p300.drop_tip()

    # Step 5: PICK_UP_TIP - 
    p300.pick_up_tip()

    # Step 6: TRANSFER - Add 15 uL Transcription Master Mix (T7 pol, rNTPs) from Tube A1 to Well A2
    p300.aspirate(15.0, reagent_rack['A1'])
    p300.dispense(15.0, reaction_plate['A2'])

    # Step 7: MIX - Mix transcription reaction in Well A2 (3 cycles x 20 uL)
    p300.mix(3, 20.0, reaction_plate['A2'])

    # Step 8: DROP_TIP - 
    p300.drop_tip()

    # Step 9: INCUBATE - Incubate reaction plate at 37°C for 2 hours for in-vitro transcription of 'rna'
    thermocycler.set_block_temperature(37.0)
    protocol.delay(seconds=7200)

    # Step 10: PICK_UP_TIP - 
    p300.pick_up_tip()

    # Step 11: TRANSFER - Transfer 10 uL transcript 'rna' (Well A2) to protein synthesis Well A3
    p300.aspirate(10.0, reaction_plate['A2'])
    p300.dispense(10.0, reaction_plate['A3'])

    # Step 12: DROP_TIP - 
    p300.drop_tip()

    # Step 13: PICK_UP_TIP - 
    p300.pick_up_tip()

    # Step 14: TRANSFER - Add 20 uL Cell-Free Protein Translation Extract from Tube A2 to Well A3
    p300.aspirate(20.0, reagent_rack['A2'])
    p300.dispense(20.0, reaction_plate['A3'])

    # Step 15: MIX - Mix cell-free translation reaction in Well A3 (5 cycles x 22 uL)
    p300.mix(5, 22.0, reaction_plate['A3'])

    # Step 16: DROP_TIP - 
    p300.drop_tip()

    # Step 17: INCUBATE - Incubate reaction plate at 30°C for 4 hours for polypeptide synthesis of 'protein'
    thermocycler.set_block_temperature(30.0)
    protocol.delay(seconds=14400)

    # Step 18: MEASURE_AND_LOG - Measure and archive sample 'protein' (PROTEIN) in Well A3 to LIMS
    protocol.comment('READOUT: Measure and archive sample 'protein' (PROTEIN) in Well A3 to LIMS')

    protocol.comment('--- BioScript Lab Protocol Execution Completed ---')