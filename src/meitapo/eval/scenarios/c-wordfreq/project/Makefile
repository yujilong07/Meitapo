CFLAGS = -std=c11 -Wall -Werror -O2

wordfreq: main.o counter.o
	$(CC) $(CFLAGS) -o $@ $^

%.o: %.c counter.h
	$(CC) $(CFLAGS) -c $<

test: wordfreq
	./wordfreq 3 < tests/input.txt > tests/actual.txt
	diff -u tests/expected.txt tests/actual.txt && echo PASS

clean:
	rm -f *.o wordfreq tests/actual.txt

.PHONY: test clean
