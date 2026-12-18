      ******************************************************************
      *  OMF CICS TERMINAL I/O AREA (DFHTIOA) - OMF-AUTHORED, NOT IBM SOURCE
      *  Purpose: provide the standard CICS TIOA prefix definition used by
      *  macro-level/BMS programs (COPY DFHTIOA / BASE=DFHTIOA overlays).
      *
      *  Evidence (IBM docs): DFHTIOA is a 12-byte TIOA prefix; TIOADBA is
      *  the terminal data begin address at offset X'0C' (after the prefix).
      *  Fields (CICS TS TIOA DSECT / CICS App Programming Reference):
      *    +0  TIOASAA  X(8)  storage accounting area
      *    +8  TIOATDL  H(2)  terminal data length
      *    +A  TIOAWCI  X(1)  write control indicator
      *    +B  TIOACLCR X(1)  WCC/CCC / line address control (TIOALAC same)
      *    +C  TIOADBA        terminal data begin address (data follows)
      *  No business semantics invented; names/sizes from IBM documentation.
      ******************************************************************
       01  DFHTIOA.
           02  TIOASAA             PIC X(8).
           02  TIOATDL             PIC S9(4) COMP.
           02  TIOAWCI             PIC X(1).
           02  TIOACLCR            PIC X(1).
           02  TIOALAC             REDEFINES TIOACLCR PIC X(1).
           02  TIOADBA             PIC X(1).
