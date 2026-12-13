/* sample.c: exercises every state of the C definition
   (block comment over several lines) */
#include <stdio.h>
#include <stdlib.h>
#include "util/list.h"
#pragma once
#define VERSION "1.4.2"
#define MAX(a, b) ((a) > (b) ? (a) : (b))
#define LOG(fmt, ...) \
    fprintf(stderr, "[%s:%d] " fmt "\n", \
            __FILE__, __LINE__, ##__VA_ARGS__) /* tail */
#undef VERSION
#if defined(DEBUG) && !defined(NDEBUG)
#  define TRACE 1
#else
#  define TRACE 0 // off
#endif

/**
 * Doc comment for a node.
 * @param next the next node, \see list_push
 */
struct node {
    int value;
    struct node *next;
    unsigned flags : 3;
};

/// A line doc comment
//! another doc comment form
typedef enum { RED = 0x1F, GREEN = 0b101, BLUE = 077 } color_t;
union u { float f; uint32_t bits; };

static const char *names[] = {"one", "two\tTAB", "say \"hi\"\n", "50%% of %d items, %-8.3f|%5s|%lu|%zu"};
static const char *joined = "first part \
second part";
char c1 = 'a', c2 = '\n', c3 = '\x41', c4 = '\'', c5 = '\0';
long big = 123456789L, hex = 0xDEADBEEFul, flt = 0;
double d1 = 3.14, d2 = .5e-3, d3 = 1e10, d4 = 2.5f, d5 = 0x1.8p3;

/* a comment */ int after_comment = 1; /**/

static int sum(struct node *head)
{
    int total = 0;
    for (struct node *n = head; n != NULL; n = n->next) {
        if (n->value < 0)
            continue;
        total += n->value;
    }
    while (total > 100) total >>= 1;
    switch (total & 3) {
    case 0: return sizeof(int);
    default: break;
    }
    return total ? total : -1;
}

int main(int argc, char **argv) {
    size_t len = strlen(argv[0]);
    printf("hello %s, %zu\n", argv[0], len);
    LOG("exit code %d", 0);
    int x = MAX(argc, 2) + TRACE;
    /* unterminated
       block comment continues
       over lines */ x++;
    return x == EOF ? EXIT_FAILURE : 0;
}
