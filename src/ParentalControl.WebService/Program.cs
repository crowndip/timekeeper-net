using Microsoft.AspNetCore.Components;
using Microsoft.AspNetCore.DataProtection;
using Microsoft.AspNetCore.HttpOverrides;
using Microsoft.EntityFrameworkCore;
using ParentalControl.WebService.Data;
using ParentalControl.WebService.Services;
using Serilog;

var builder = WebApplication.CreateBuilder(args);

Log.Logger = new LoggerConfiguration()
    .ReadFrom.Configuration(builder.Configuration)
    .Enrich.FromLogContext()
    .WriteTo.Console()
    .CreateLogger();

try
{
    Log.Information("Starting Parental Control Web Service");

    builder.Host.UseSerilog();

    var connectionString = builder.Configuration.GetConnectionString("DefaultConnection");
    if (string.IsNullOrEmpty(connectionString))
        throw new InvalidOperationException("Database connection string is not configured");

    builder.Services.AddDbContext<AppDbContext>(options =>
        options.UseNpgsql(connectionString)
            .EnableSensitiveDataLogging(builder.Environment.IsDevelopment())
            .EnableDetailedErrors(builder.Environment.IsDevelopment()));

    builder.Services.AddSingleton<IClockService, ClockService>();
    builder.Services.AddScoped<ITimeCalculationService, TimeCalculationService>();
    builder.Services.AddScoped<IUserResolutionService, UserResolutionService>();
    builder.Services.AddScoped<IDatabaseInitializationService, DatabaseInitializationService>();
    builder.Services.AddScoped<IUsageReportService, UsageReportService>();
    builder.Services.AddScoped<AuthService>();
    builder.Services.AddScoped<ManualMigrationService>();
    builder.Services.AddSingleton<LocalizationService>();
    builder.Services.AddScoped<LanguageService>();
    builder.Services.AddHttpContextAccessor();

    builder.Services.AddHttpClient();
    builder.Services.AddScoped(sp => 
    {
        var navigationManager = sp.GetRequiredService<NavigationManager>();
        return new HttpClient { BaseAddress = new Uri(navigationManager.BaseUri) };
    });

    builder.Services.AddControllers();
    builder.Services.AddEndpointsApiExplorer();
    builder.Services.AddSwaggerGen(c =>
    {
        c.SwaggerDoc("v1", new() { Title = "Parental Control API", Version = "v1" });
    });

    builder.Services.AddRazorPages();
    builder.Services.AddServerSideBlazor();
    
    // Configurable so this can run outside the Docker image (where /app/keys is the
    // container's writable volume mount) without crashing on a read-only/nonexistent path.
    var dataProtectionKeysPath = builder.Configuration["ParentalControl:DataProtectionKeysPath"] ?? "/app/keys";
    builder.Services.AddDataProtection()
        .PersistKeysToFileSystem(new DirectoryInfo(dataProtectionKeysPath));
    
    builder.Services.AddDistributedMemoryCache();
    builder.Services.AddSession(options =>
    {
        options.IdleTimeout = TimeSpan.FromHours(8);
        options.Cookie.HttpOnly = true;
        options.Cookie.IsEssential = true;
    });

    builder.Services.AddHealthChecks()
        .AddNpgSql(connectionString, name: "database");

    var app = builder.Build();

    // Apply migrations on startup
    using (var scope = app.Services.CreateScope())
    {
        var db = scope.ServiceProvider.GetRequiredService<AppDbContext>();
        try
        {
            var canConnect = await db.Database.CanConnectAsync();
            if (!canConnect)
            {
                Log.Warning("Cannot connect to database. Connection string: {ConnectionString}", 
                    connectionString.Replace(builder.Configuration["DbPassword"] ?? "", "***"));
            }
            else
            {
                // An existing installation (any migration already applied) is upgraded
                // automatically, so a release that adds a migration needs no human action.
                // Only a completely empty database waits for the explicit /setup step.
                // (IsDatabaseInitializedAsync() is false while migrations are pending, so it
                // must not gate this -- that left upgraded servers stuck on "visit /setup".)
                var applied = await db.Database.GetAppliedMigrationsAsync();
                if (!applied.Any())
                {
                    Log.Warning("Database not initialized. Visit /setup to initialize.");
                }
                else
                {
                    var pending = (await db.Database.GetPendingMigrationsAsync()).ToList();
                    await db.Database.MigrateAsync();
                    Log.Information("Database migrations applied successfully ({PendingCount} pending: {Pending})",
                        pending.Count, string.Join(", ", pending));
                }
            }
        }
        catch (Exception ex)
        {
            Log.Warning(ex, "Database check failed. Connection string: {ConnectionString}", 
                connectionString.Replace(builder.Configuration["DbPassword"] ?? "", "***"));
        }
        
        // Force LocalizationService to load at startup
        var localizationService = scope.ServiceProvider.GetRequiredService<LocalizationService>();
        Log.Information("LocalizationService initialized");
    }

    if (app.Environment.IsDevelopment())
    {
        app.UseSwagger();
        app.UseSwaggerUI();
    }

    // Only trust X-Forwarded-For when explicitly told there's a reverse proxy in front
    // (nginx per this deployment's documented setup) -- otherwise a direct caller could
    // spoof their own source IP and dodge the login-throttle in AuthController. Off by
    // default; the parent enables it once nginx is actually in place.
    if (builder.Configuration.GetValue("ParentalControl:TrustForwardedHeaders", false))
    {
        var forwardedHeadersOptions = new ForwardedHeadersOptions
        {
            ForwardedHeaders = ForwardedHeaders.XForwardedFor | ForwardedHeaders.XForwardedProto,
            ForwardLimit = 1
        };
        // The proxy's own container/host address varies by deployment (docker bridge
        // subnet, host networking, etc.) and isn't knowable in advance. Enabling this
        // setting at all *is* the trust decision -- clear the default loopback-only
        // restriction so it isn't silently ignored behind a non-loopback proxy.
        forwardedHeadersOptions.KnownIPNetworks.Clear();
        forwardedHeadersOptions.KnownProxies.Clear();
        app.UseForwardedHeaders(forwardedHeadersOptions);
    }

    app.UseSerilogRequestLogging();
    app.UseStaticFiles();
    app.UseRouting();
    app.UseSession();

    app.MapControllers();
    app.MapBlazorHub();
    app.MapFallbackToPage("/_Host");

    app.MapHealthChecks("/health");

    app.Run();
}
catch (Exception ex)
{
    Log.Fatal(ex, "Application terminated unexpectedly");
    throw;
}
finally
{
    Log.CloseAndFlush();
}
