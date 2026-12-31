import QtQuick
import qs.Common

QtObject {
    readonly property string helperPath: decodeURIComponent(
        Qt.resolvedUrl("linear_helper.py").toString().replace(/^file:\/\//, "")
    )

    function check(done) {
        Proc.runCommand("linear.depCheck", ["python3", helperPath, "--check"], (stdout, exitCode) => {
            if (exitCode === 0) {
                done(null);
                return;
            }
            done({
                title: "Python 3.9+ is required",
                details: "Linear Tickets needs Python 3.9 or newer (standard library only, no pip packages required)."
            });
        });
    }
}
