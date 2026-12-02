#define _POSIX_C_SOURCE 200809L
#include <stdlib.h>
#include <string.h>

#include "counter.h"

void counter_add(Counter *c, const char *word) {
    for (size_t i = 0; i < c->len; i++) {
        if (strcmp(c->items[i].word, word) == 0) {
            c->items[i].count++;
            return;
        }
    }
    if (c->len == c->cap) {
        c->cap = c->cap ? c->cap * 2 : 16;
        c->items = realloc(c->items, c->cap * sizeof *c->items);
    }
    c->items[c->len++] = (Entry){strdup(word), 1};
}

/* Most frequent first; equal counts in alphabetical order. */
static int by_count(const void *a, const void *b) {
    const Entry *x = a, *y = b;
    if (x->count != y->count)
        return y->count - x->count;
    return strcmp(x->word, y->word);
}

void counter_sort(Counter *c) {
    qsort(c->items, c->len, sizeof *c->items, by_count);
}

void counter_free(Counter *c) {
    for (size_t i = 0; i < c->len; i++)
        free(c->items[i].word);
    free(c->items);
}
