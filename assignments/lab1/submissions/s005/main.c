#include <stdio.h>

int main(void) {
    int n = 1;
    long long total = 0;
    while (scanf("%d", &n) != 1 || n <= 0) {
        printf("Invalid input\n");
        if (n <= 0) return 0;
    }
    for (int k = 0; k < n; k++) {
        long long v;
        scanf("%lld", &v);
        total += v;
    }
    printf("%lld\n", total);
    return 0;
}
