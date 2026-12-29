// Broken on purpose: two threads add to one plain counter.
#include <cstdio>
#include <thread>

int main() {
    int counter = 0;
    auto add = [&] { for (int i = 0; i < 100'000; i++) counter++; };
    std::thread a(add), b(add);
    a.join();
    b.join();
    std::printf("expected 200000, got %d\n", counter);
}
