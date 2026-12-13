# Sample Makefile exercising every state
.PHONY: all clean test install
.DEFAULT_GOAL := all

CC      ?= gcc
CFLAGS  := -O2 -Wall \
           -Wextra \
           -I$(CURDIR)/include
LDLIBS  += -lm
export PATH := $(HOME)/bin:$(PATH)
override VERBOSE = 0
SRCS = $(wildcard src/*.c)
OBJS = $(patsubst src/%.c,build/%.o,$(SRCS))
VERSION != git describe --tags
NAME = ${PROJECT}-$(VERSION)
LIST = $(if $(A),$(shell echo (x)),${sort b a ${if $(B),{y},z}})

-include deps.mk
include config.mk

ifeq ($(OS),Windows_NT)
  EXE := .exe
else ifdef DEBUG
  CFLAGS += -g
else
  EXE :=
endif
ifndef QUIET
  Q =
endif

define HELP_TEXT
Usage: make [target]   # shown to the user
  all     build $(NAME)
  total: $$((1 + 2))
endef

all: $(OBJS) | build
	@echo "Linking $@ from $^"
	$(CC) $(CFLAGS) -o $@ $^ $(LDLIBS)

build/%.o: src/%.c Makefile
	-@mkdir -p $(dir $@)
	$(CC) -c $< -o $@ && echo 'compiled $<' ; \
	if [ -f "$@" ]; then \
	  echo "ok: $$(basename $@)"; \
	else \
	  exit 1; \
	fi

clean:
	$(RM) -r build *.o # remove artifacts
	$(foreach d,$(DIRS),$(MAKE) -C $(d) clean;)

test: all
	@$(shell echo ${VERSION}) "unterminated
	./run-tests --count=3
