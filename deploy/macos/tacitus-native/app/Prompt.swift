// A macOS permission prompt stays on the screen until the person answers it.
// The thread that asks answers every request but Mail's, one at a time, so it
// waits for a person only so long, then says that the prompt is still open and serves the next request.

import Foundation

final class Prompts {
    /// Seconds one request waits for a person. `serve` keeps it well under
    /// the time a sender waits for its answer (60 seconds).
    var wait: Double = 300
    private var open: [String: DispatchSemaphore] = [:]

    /// Asks with `request`, which calls its argument once the person has
    /// answered. False: the prompt is still open. The next call waits for
    /// that prompt and shows no second one.
    func answered(_ name: String, until: DispatchTime, _ request: (@escaping () -> Void) -> Void) -> Bool {
        let done = open[name] ?? DispatchSemaphore(value: 0)
        if open[name] == nil {
            open[name] = done
            request { done.signal() }
        }
        guard done.wait(timeout: until) == .success else { return false }
        open[name] = nil
        return true
    }
}
