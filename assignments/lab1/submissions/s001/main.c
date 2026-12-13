#include <stdio.h>

int main() {
  int n;
  long long s = 0;
  if (scanf("%d", &n) != 1 || n <= 0) {
    printf("Invalid input\n");
    return 0;
  }
  for (int i = 0; i < n; i++) {
    int x;
    scanf("%d", &x);
    s += x;
  }
  //printf("n=%d\n", n);
  printf("%lld\n", s);
  return 0;
}
