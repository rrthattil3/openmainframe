      ******************************************************************
      *  OMF STANDARD CICS EXEC INTERFACE BLOCK (DFHEIBLK)
      ******************************************************************
       01  DFHEIBLK.
           02  EIBTIME         PIC S9(7) COMP-3 VALUE ZERO.
           02  EIBDATE         PIC S9(7) COMP-3 VALUE ZERO.
           02  EIBTRNID        PIC X(4) VALUE SPACES.
           02  EIBTASKN        PIC S9(7) COMP-3 VALUE ZERO.
           02  EIBTRMID        PIC X(4) VALUE SPACES.
           02  DFHEIGDI        PIC S9(4) COMP VALUE ZERO.
           02  EIBCPOSN        PIC S9(4) COMP VALUE ZERO.
           02  EIBCALEN        PIC S9(4) COMP VALUE ZERO.
           02  EIBAID          PIC X(1) VALUE X'7D'.
           02  EIBFN           PIC X(2) VALUE LOW-VALUES.
           02  EIBRCODE        PIC X(6) VALUE LOW-VALUES.
           02  EIBDS           PIC X(8) VALUE SPACES.
           02  EIBREQID        PIC X(8) VALUE SPACES.
           02  EIBRSRCE        PIC X(8) VALUE SPACES.
           02  EIBSYNC         PIC X(1) VALUE LOW-VALUES.
           02  EIBFREE         PIC X(1) VALUE LOW-VALUES.
           02  EIBRECV         PIC X(1) VALUE LOW-VALUES.
           02  EIBSEND         PIC X(1) VALUE LOW-VALUES.
           02  EIBATT          PIC X(1) VALUE LOW-VALUES.
           02  EIBEOC          PIC X(1) VALUE LOW-VALUES.
           02  EIBFMH          PIC X(1) VALUE LOW-VALUES.
           02  EIBCOMPL        PIC X(1) VALUE LOW-VALUES.
           02  EIBSIG          PIC X(1) VALUE LOW-VALUES.
           02  EIBCONF         PIC X(1) VALUE LOW-VALUES.
           02  EIBERR          PIC X(1) VALUE LOW-VALUES.
           02  EIBERRCD        PIC X(4) VALUE LOW-VALUES.
           02  EIBSYNRB        PIC X(1) VALUE LOW-VALUES.
           02  EIBNODAT        PIC X(1) VALUE LOW-VALUES.
           02  EIBRESP         PIC S9(8) COMP VALUE ZERO.
           02  EIBRESP2        PIC S9(8) COMP VALUE ZERO.
           02  EIBRLDBK        PIC X(1) VALUE LOW-VALUES.

