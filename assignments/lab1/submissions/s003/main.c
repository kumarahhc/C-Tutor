/**
 * @file main.c
 * @brief Program to calculate the sum of n integers read from standard input.
 *
 * This program reads an integer n, followed by n integers, and prints their sum.
 * It handles invalid input gracefully by printing an error message.
 */

#include <stdio.h>
#include <stdlib.h>
#include <stdbool.h>

/**
 * @brief Reads a 64-bit integer from standard input.
 * @param value Pointer to store the read value.
 * @return true if the value was read successfully, false otherwise.
 */
static bool read_long_long(long long *const value) {
    // Check if scanf successfully read exactly one value
    return scanf("%lld", value) == 1;
}

/**
 * @brief Main function - entry point of the program.
 * @return EXIT_SUCCESS on completion.
 */
int main(void) {
    long long count = 0;

    // Read the number of elements and validate the input
    if (!read_long_long(&count) || count <= 0) {
        printf("Invalid input\n");
        return EXIT_SUCCESS;
    }

    long long total_sum = 0;  // Use long long to prevent overflow

    // Iterate over each element and accumulate the sum
    for (long long index = 0; index < count; index++) {
        long long current_value = 0;

        // Handle the edge case where an element cannot be read
        if (!read_long_long(&current_value)) {
            printf("Invalid input\n");
            return EXIT_SUCCESS;
        }

        total_sum += current_value;  // Add the current value to the total sum
    }

    // Print the final result
    printf("%lld\n", total_sum);

    return EXIT_SUCCESS;
}
