#ifndef COUNTER_H
#define COUNTER_H

#include <stddef.h>

typedef struct {
    char *word;
    int count;
} Entry;

typedef struct {
    Entry *items;
    size_t len, cap;
} Counter;

void counter_add(Counter *c, const char *word);
void counter_sort(Counter *c);
void counter_free(Counter *c);

#endif
