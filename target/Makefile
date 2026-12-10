# source ~/qnx800/qnxsdp-env.sh && make
V ?= gcc_ntox86_64
CFLAGS ?= -O2 -Wall -Wextra -std=gnu11
all: armd leashd pilot keeper leashtap
armd: armd.c leash.h ; qcc -V$(V) $(CFLAGS) -o $@ $< -lm
leashd: leashd.c leash.h ; qcc -V$(V) $(CFLAGS) -o $@ $< -lm
pilot: pilot.c leash.h policy.h policy_nn.h ; qcc -V$(V) $(CFLAGS) -o $@ $< -lm
keeper: keeper.c leash.h ; qcc -V$(V) $(CFLAGS) -o $@ $<
clean: ; rm -f armd leashd pilot keeper
.PHONY: all clean
leashtap: leashtap.c leash.h ; qcc -V$(V) $(CFLAGS) -o $@ $<
