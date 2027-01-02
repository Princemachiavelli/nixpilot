# JLCPCB order sheet: Rev 2.4

These are the options for the JLCPCB order of 5 assembled boards. They were set and examined on the JLCPCB site on
2027-01-01, up to the "Quote & Order" page. **Nothing is ordered, and the cart was empty.**

## Text fields that need data

| Page | Field | State on 2027-01-01 | What to do |
| --- | --- | --- | --- |
| Quote & Order | **Product Description**, text field "Enter a clear description" (maximum 200 characters) | **EMPTY: add the text** | Copy the text below |
| Checkout | Shipping address, telephone number, and account type (person or company) | Not opened | Fill in, or make sure that the saved data is correct |
| Checkout | EIN | Not opened | Only for a company. Not mandatory below $2,500 |
| Checkout | 10-digit HTS code, only if JLCPCB or the carrier asks | Not opened | `8537.10.9170` |
| Checkout | Coupon | Not opened | $15 and $20 coupons were shown. Their conditions were not examined |
| Quote & Order | Remark | Empty | Optional. Keep it empty |
| PCB options | PCB Remark | Empty | Optional. Keep it empty |
| Top of the order page | Project name | `gerbers` | Optional. `cruise_switch_can_rev2.4` is easier to find later |

Text for **Product Description**, after you select "Sensor\Controller\Precision Instrument" and then "Others":

```text
Generic relay and I/O control board, 12 V DC, assembled PCB, not programmed, HS 8537.10
```

## Files

Upload these three files from [`manufacturing/`](manufacturing/) (commit `51860fc`). The same files are on air1 in
`/Users/jhoffer/Downloads/cruise_switch_can_rev2.4/`.

| File | SHA-256 |
| --- | --- |
| `gerbers.zip` | `1fb24a71b1b2f1eec1df116e0aadb0141bd5a8f6c182a2c6afc95b1885265f3f` |
| `bom_jlcpcb.csv` | `b9c22b3e81fcd80d0b9a9239ba55818837b61e7e41e696cdaaaadf003390b885` |
| `cpl_jlcpcb.csv` | `2dbd669ec44c5c8e1634d1693cab03e4a7180c76e2b2ef14f5a68e67aa5ceb72` |

If a checksum is different, the results on this page are not valid for that file. Upload the files again and do all
checks again. The correct upload shows "Detected 4 layer board of 40x45mm", "Rev 2.4" and four screw holes.

If JLCPCB asks for edge rails, obey the limits in step 1 of [Order from JLCPCB](README.md#order-from-jlcpcb).

## PCB options

| Option | Value |
| --- | --- |
| Base material, layers, dimensions | FR-4, 4, 45 × 40 mm |
| PCB quantity | 5 |
| Product type | Industrial/Consumer electronics |
| Different design | 1 |
| Delivery format | Single PCB |
| Thickness | 1.6 mm |
| PCB color, silkscreen | Green, White |
| **Material type** | **FR4 TG155** |
| **Surface finish, gold thickness** | **ENIG, 1 U"** |
| Outer copper, inner copper | 1 oz, 0.5 oz |
| **Specify layer sequence** | **Yes** (see the next table) |
| Specify stackup | No |
| Via covering | Plugged ("Tented" is not available for this board) |
| Via plating method | Not specified |
| Minimum via hole size/diameter | 0.3 mm/(0.4/0.45 mm) |
| Board outline tolerance | ±0.2 mm (Regular) |
| **Confirm production file** | **Yes**, with "Do not confirm automatically" |
| Mark on PCB | Remove Mark |
| Electrical test | Flying Probe Fully Test |
| Gold fingers, castellated holes, press-fit holes, edge plating, blind slots | No |
| UL marking, backdrill, humidity indicator card | No |
| Advanced options | Not opened. Keep the defaults |

| Layer | File |
| --- | --- |
| L1 (Top layer) | `cruise_switch_can-F_Cu.gtl` |
| L2 (Inner layer1) | `cruise_switch_can-In1_Cu.g1` |
| L3 (Inner layer2) | `cruise_switch_can-In2_Cu.g2` |
| L4 (Bottom layer) | `cruise_switch_can-B_Cu.gbl` |

## Assembly options

| Option | Value |
| --- | --- |
| **PCBA type** | **Economic** |
| Assembly side | Top Side |
| PCBA quantity | 5 |
| Tooling holes | Added by JLCPCB |
| **Confirm parts placement** | **Yes**, with "Do not confirm automatically" |
| Stencil storage, fixture storage | No |
| Parts selection | By Customer (Self-Service) |
| Solder paste | High temp. |
| Nitrogen reflow soldering | Yes (for Economic) |
| Packaging | Antistatic bubble film |
| Bake components, board cleaning, conformal coating | No |
| Special stencil, depanel boards, photo confirmation | No |
| Flying probe test, function test, other requirements | No |
| Parts | All 39 types selected. JLCPCB also solders `J1`, `J2` and `JP1` |

## Customs and tariff

| Item | Selection |
| --- | --- |
| Product Description menu | "Sensor\Controller\Precision Instrument", then "Others", then the text above |
| HS code | **8537.10** (US: `8537.10.9170`) |
| Second choice | "Circuit Control - HS Code 853890". It is for parts of control equipment, so it fits less well |
| Do not use | "Elevator Controller - HS Code 853710". The code is correct, but the description is false |
| Shipping terms | **DDP** (JLCPCB pays the duty in advance) |

- The description is generic because the software is loaded in the USA. The board has the text "CRUISE SWITCH
  INTERPOSER" on it. If JLCPCB or customs asks about its use, tell them.
- US Customs used 8537.10 for similar control boards, for example in ruling
  [N302435](https://open-gov.usebase.io/rulings/N302435). JLCPCB can replace the code.
- With DDP, JLCPCB takes a flat **37.5%** for PCB and assembly orders since 2026-12-31
  ([tariff FAQ](https://jlcpcb.com/help/article/us-tariff-policy-faq)). It says that it does not charge or refund the
  difference to the actual duty. The calculated actual duty is 40.2% (25% + 12.5% + 2.7%). With CPT, you pay the
  actual duty.

## Price on 2027-01-01

| Item | Price |
| --- | --- |
| PCB | $23.20 |
| Components | $50.31 |
| Extended components fee | $37.08 |
| Setup, stencil, soldering and other fees | $18.50 |
| **Total without shipping and tariff** | **$129.09** |
| Tariff, 37.5% (estimate) | $48.41 |
| Shipping | Not known. The weight is 497.70 g |

## Checks

Results on 2027-01-01:

- [x] 39 of 39 part types matched.
- [x] `verify_jlc.py --export` passed with the BOM from the order page: 88 parts, no warnings.
- [x] Placement viewer: diode bands, LED and `C1` polarity, and pin 1 marks are correct.

Before you pay:

- [ ] The **Product Description** text field is not empty.
- [ ] The checksums of the files agree with this page.
- [ ] The shipping method is DDP, and the import tax is approximately $48.

After the order (production waits for your approval):

- [ ] Examine the production file. Look at the vias near the pads, because some can be not fully plugged.
- [ ] Examine the final parts placement, then approve it.
- [ ] After delivery, test each `K1` before use in the vehicle. The relay must switch at 3.75 V or less at room
      temperature. Each closed contact must be 100 mΩ or less, with the relay off and on. Reason: the oven of
      Economic assembly (255 ± 5 °C) is hotter than the reflow peak that Hongfa recommends (245 °C).
