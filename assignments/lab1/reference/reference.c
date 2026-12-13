#include <stdio.h>

int main(void) {
    long long n;
    if (scanf("%lld", &n) != 1 || n <= 0) {
        printf("Invalid input\n");
        return 0;
    }
    long long sum = 0;
    for (long long i = 0; i < n; i++) {
        long long x;
        if (scanf("%lld", &x) != 1) {
            printf("Invalid input\n");
            return 0;
        }
        sum += x;
    }
    printf("%lld\n", sum);
    return 0;
}
