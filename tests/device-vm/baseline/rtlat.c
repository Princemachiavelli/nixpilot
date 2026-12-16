// rtlat: wake-up latency of SCHED_FIFO threads, one on each given CPU (as cyclictest -m -p PRIO -i INTERVAL -a CPUS).
// Each thread sleeps to an absolute time (clock_nanosleep) every INTERVAL microseconds and measures how late it wakes.
// usage: rtlat PRIO INTERVAL_US SECONDS CPU...
// One line per CPU, microseconds: cpu N samples S min A avg B p99 C p999 D max E
#define _GNU_SOURCE
#include <pthread.h>
#include <sched.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/mman.h>
#include <time.h>

#define HIST 10000 // microseconds; the last bucket counts all later wake-ups

struct thread {
  int cpu, prio, err;
  long interval_ns, loops, min, max, sum, n;
  unsigned hist[HIST + 1];
};

static void *run(void *arg) {
  struct thread *t = arg;
  cpu_set_t set;
  CPU_ZERO(&set);
  CPU_SET(t->cpu, &set);
  if (pthread_setaffinity_np(pthread_self(), sizeof set, &set)) { t->err = 1; return NULL; }
  struct sched_param p = { .sched_priority = t->prio };
  if (pthread_setschedparam(pthread_self(), SCHED_FIFO, &p)) { t->err = 2; return NULL; }
  struct timespec next, now;
  clock_gettime(CLOCK_MONOTONIC, &next);
  t->min = 1L << 62;
  for (long i = 0; i < t->loops; i++) {
    next.tv_nsec += t->interval_ns;
    while (next.tv_nsec >= 1000000000) { next.tv_nsec -= 1000000000; next.tv_sec++; }
    clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &next, NULL);
    clock_gettime(CLOCK_MONOTONIC, &now);
    long us = ((now.tv_sec - next.tv_sec) * 1000000000L + (now.tv_nsec - next.tv_nsec)) / 1000;
    if (us < 0) us = 0;
    if (us < t->min) t->min = us;
    if (us > t->max) t->max = us;
    t->sum += us;
    t->n++;
    t->hist[us < HIST ? us : HIST]++;
  }
  return NULL;
}

static long percentile(const struct thread *t, double q) {
  long want = (long)(q * t->n), count = 0;
  for (int i = 0; i <= HIST; i++) {
    count += t->hist[i];
    if (count > want) return i;
  }
  return HIST;
}

int main(int argc, char **argv) {
  if (argc < 5) {
    fprintf(stderr, "usage: rtlat PRIO INTERVAL_US SECONDS CPU...\n");
    return 2;
  }
  int prio = atoi(argv[1]), n = argc - 4;
  long interval = atol(argv[2]), seconds = atol(argv[3]);
  if (mlockall(MCL_CURRENT | MCL_FUTURE)) perror("mlockall");
  struct thread *ts = calloc(n, sizeof *ts);
  pthread_t *th = calloc(n, sizeof *th);
  for (int i = 0; i < n; i++) {
    ts[i].cpu = atoi(argv[4 + i]);
    ts[i].prio = prio;
    ts[i].interval_ns = interval * 1000;
    ts[i].loops = seconds * 1000000 / interval;
    pthread_create(&th[i], NULL, run, &ts[i]);
  }
  int rc = 0;
  for (int i = 0; i < n; i++) {
    pthread_join(th[i], NULL);
    struct thread *t = &ts[i];
    if (t->err) {
      printf("cpu %d error %s\n", t->cpu, t->err == 1 ? "affinity" : "sched_fifo");
      rc = 1;
      continue;
    }
    printf("cpu %d samples %ld min %ld avg %ld p99 %ld p999 %ld max %ld\n", t->cpu, t->n, t->min,
           t->sum / (t->n ? t->n : 1), percentile(t, 0.99), percentile(t, 0.999), t->max);
  }
  return rc;
}
