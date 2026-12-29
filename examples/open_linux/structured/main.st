(* 三件装箱模拟。T#20ms 周期，每次扫描处理新的一盘，未使用 RETAIN。
   所有输入和输出只在内存中，初值为 0 或 FALSE，整盘结果每次重算。
   A_G、B_G、C_G 是克数，各限于 0..1000 g，目标限于 0..3000 g。
   REVERSE 为真时先取 C 再取 B、A。MODE 选择下方的装箱规则。 *)
PROGRAM MAIN
VAR_INPUT
    MODE : INT := 0;
    A_G : INT := 0;
    B_G : INT := 0;
    C_G : INT := 0;
    TARGET_G : INT := 0;
    REVERSE : BOOL := FALSE;
END_VAR
VAR_OUTPUT
    COUNTED : INT := 0;  (* 已装件数，0..3 *)
    TOTAL_G : INT := 0;  (* 已装总重，0..3000 g *)
    PEAK_G : INT := 0;   (* 已装最重单件，0..1000 g *)
    REACHED : BOOL := FALSE;
    VALID : BOOL := FALSE;
END_VAR
VAR
    TRAY : ARRAY[1..3] OF INT;
    GOAL_G : INT := 0;
    IDX : INT := 0;
END_VAR

GOAL_G := LIMIT(0, TARGET_G, 3000);
TRAY[1] := LIMIT(0, SEL(REVERSE, A_G, C_G), 1000);
TRAY[2] := LIMIT(0, B_G, 1000);
TRAY[3] := LIMIT(0, SEL(REVERSE, C_G, A_G), 1000);
COUNTED := 0;
TOTAL_G := 0;
PEAK_G := 0;
REACHED := FALSE;
VALID := FALSE;

CASE MODE OF
    0..1:
        (* 0 全装。1 在下一件会超重时退出，刚好等于目标仍可装入。 *)
        FOR IDX := 1 TO 3 DO
            IF (MODE = 1) AND (TOTAL_G + TRAY[IDX] > GOAL_G) THEN
                EXIT;
            END_IF;
            COUNTED := COUNTED + 1;
            TOTAL_G := TOTAL_G + TRAY[IDX];
            PEAK_G := MAX(PEAK_G, TRAY[IDX]);
        END_FOR;
    2:
        (* 先检查目标，零目标时直接结束。先递增再读取，下标始终在 1..3。 *)
        WHILE (COUNTED < 3) AND (TOTAL_G < GOAL_G) DO
            COUNTED := COUNTED + 1;
            TOTAL_G := TOTAL_G + TRAY[COUNTED];
            PEAK_G := MAX(PEAK_G, TRAY[COUNTED]);
        END_WHILE;
    3:
        (* 至少装一件，达到目标或取完三件时结束。 *)
        REPEAT
            COUNTED := COUNTED + 1;
            TOTAL_G := TOTAL_G + TRAY[COUNTED];
            PEAK_G := MAX(PEAK_G, TRAY[COUNTED]);
        UNTIL (COUNTED >= 3) OR (TOTAL_G >= GOAL_G) END_REPEAT;
    ELSE
        (* 无效模式保留本次清零结果。下一扫描可立即选择正常模式。 *)
        RETURN;
END_CASE;

REACHED := TOTAL_G >= GOAL_G;
VALID := TRUE;
END_PROGRAM

CONFIGURATION Config0
RESOURCE Res0 ON PLC
    TASK scan (INTERVAL := T#20ms, PRIORITY := 0);
    PROGRAM instance0 WITH scan : MAIN;
END_RESOURCE
END_CONFIGURATION
