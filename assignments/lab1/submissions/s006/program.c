#include <stdio.h>

int main() {
    int count;
    long long result = 0;
    if (scanf("%d", &count) != 1 || count <= 0) {
        printf("Invalid input\n");
        return 0;
    }
    for (int j = 0; j < count; j++) {
        int value;
        scanf("%d", &value);
        result += value;
    }
    printf("%lld\n", result);
    return 0;
}
