use AppleScript version "2.4"
use scripting additions

using terms from application id "com.pixelmatorteam.pixelmator.x"
on run argv
	set appPath to item 1 of argv
	set documentPath to item 2 of argv
	set outputPath to item 3 of argv
	set formatName to item 4 of argv
	set appLocation to (POSIX file appPath) as alias
	set documentFile to POSIX file documentPath
	set outputFile to POSIX file outputPath
	set targetDocument to missing value

	tell application appLocation
		try
			set targetDocument to open documentFile
			if formatName is "jpeg" then
				export targetDocument to outputFile as JPEG
			else if formatName is "tiff" then
				export targetDocument to outputFile as TIFF
			else
				export targetDocument to outputFile as PNG
			end if
			close targetDocument saving no
			return "OK"
		on error errorMessage number errorNumber
			if targetDocument is not missing value then
				try
					close targetDocument saving no
				end try
			end if
			error errorMessage number errorNumber
		end try
	end tell
end run
end using terms from
