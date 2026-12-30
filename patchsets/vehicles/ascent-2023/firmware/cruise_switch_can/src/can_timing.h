// CAN bit timing: 500 kbit/s from the 16 MHz crystal (FDCAN kernel clock = PCLK = 16 MHz).
// tests/test_logic.c calculates the bit rate and the sample point from these values.
#ifndef CAN_TIMING_H
#define CAN_TIMING_H

#define CAN_CLOCK_HZ 16000000u
#define CAN_PRESCALER 2u // time quantum = 125 ns
#define CAN_TSEG1_TQ 13u // propagation segment + phase segment 1
#define CAN_TSEG2_TQ 2u
#define CAN_SJW_TQ 2u

// FDCAN_NBTP: NSJW [31:25], NBRP [24:16], NTSEG1 [15:8], NTSEG2 [6:0]; each field holds value - 1
#define CAN_NBTP_VALUE \
  (((CAN_SJW_TQ - 1u) << 25) | ((CAN_PRESCALER - 1u) << 16) | ((CAN_TSEG1_TQ - 1u) << 8) | (CAN_TSEG2_TQ - 1u))

#endif
