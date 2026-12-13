// sample.cpp: exercises every state of the C++ definition
#include <iostream>
#include <vector>
#include "widget.hpp"
#define SQUARE(x) ((x) * (x))
#define DECLARE(name) \
    int name##_count = 0; \
    void name##_reset();
#ifdef __cplusplus
#pragma GCC diagnostic ignored "-Wunused"
#endif

/**
 * A documented class.
 * @tparam T element type
 * \brief stores things
 */
template <typename T>
class Box : public Base {
public:
    explicit Box(T value) noexcept : value_(std::move(value)) {}
    [[nodiscard]] const T &get() const { return value_; }
    virtual ~Box() = default;
private:
    T value_;
};

namespace util::detail {

enum class Level : unsigned char { Low = 1, High = 0xFFu };
struct Point { double x = 0.0, y = 1'000.5; };

constexpr auto kMask = 0b1010'1010;
constexpr int kBig = 1'000'000;

static const char *raw = R"json({
  "name": "multi-line raw string",
  "path": "C:\dir\file"
})json";
static const char *plain = R"(no delimiter)";
const char *esc = "tab\t, newline\n, unicode \u00e9, hex \x7f, %d and %5.2f";
char32_t ch = U'x';
auto wide = L"wide string";

} // namespace util::detail

/// Free function with a lambda
template <class It>
int count_if_positive(It first, It last) {
    int n = 0;
    auto is_pos = [](int v) { return v > 0; };
    for (auto it = first; it != last; ++it) {
        if (is_pos(*it)) ++n;
    }
    try {
        throw std::runtime_error("failed");
    } catch (const std::exception &e) {
        std::cerr << e.what() << std::endl;
    }
    return n;
}

int main() {
    std::vector<int> v{1, 2, 3};
    std::unique_ptr<Box<int>> p = std::make_unique<Box<int>>(42);
    bool ok = v.empty() ? false : true; /* inline */
    Box<double> *q = nullptr;
    using namespace std;
    cout << count_if_positive(v.begin(), v.end()) << "\n";
    return SQUARE(2) > 3 && ok ? 0 : 1;
}
