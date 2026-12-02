/* wordfreq: print the N most frequent words of standard input (default 3). */
#include <stdio.h>
#include <ctype.h>
#include <stdlib.h>

#include "counter.h"

#define MAX_WORD 64

int main(int argc, char **argv) {
    int top = argc > 1 ? atoi(argv[1]) : 3;
    Counter c = {0};
    char word[MAX_WORD];
    size_t n = 0;
    int ch;
    while ((ch = getchar()) != EOF) {
        if (isalpha(ch)) {
            if (n < MAX_WORD - 1)
                word[n++] = (char)tolower(ch);
        } else if (n > 0) {
            word[n] = '\0';
            counter_add(&c, word);
            n = 0;
        }
    }
    if (n > 0) {
        word[n] = '\0';
        counter_add(&c, word);
    }
    counter_sort(&c);
    for (size_t i = 0; i < c.len && (int)i < top; i++)
        printf("%d %s\n", c.items[i].count, c.items[i].word);
    counter_free(&c);
    return 0;
}
