#pragma once

typedef struct BtrcWinRecord BtrcWinRecord;

BtrcWinRecord *btrcIpcWinRecordOpen(const char *path, int listener);
BtrcWinRecord *btrcIpcWinRecordAccept(int listener);
int btrcIpcWinRecordToken(const BtrcWinRecord *record);
void btrcIpcWinRecordRelease(BtrcWinRecord *record);
int btrcIpcWinRecordReceive(int token, char *data, int size);
int btrcIpcWinRecordSend(int token, char *data, int size);
int btrcIpcWinRecordWritable(int token, int milliseconds);
int btrcIpcWinRecordWait(int first, int second, int external, int writeFirst, int writeSecond, int milliseconds);
