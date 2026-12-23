namespace ParentalControl.WebService.Services;

/// <summary>
/// Strips line breaks from client-supplied values before they are written to the log, so a
/// crafted value can't forge additional log entries (CodeQL cs/log-forging).
/// </summary>
public static class LogSanitizer
{
    public static string Clean(string? value) =>
        value is null ? string.Empty : value.Replace("\r", string.Empty).Replace("\n", string.Empty);

    public static string Clean(Guid value) => Clean(value.ToString("D"));
}
