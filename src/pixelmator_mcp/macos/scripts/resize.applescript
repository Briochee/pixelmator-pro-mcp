use AppleScript version "2.4"
use scripting additions

using terms from application id "com.pixelmatorteam.pixelmator.x"
on run argv
	set appPath to item 1 of argv
	set documentPath to item 2 of argv
	set targetWidth to (item 3 of argv) as integer
	set targetHeight to (item 4 of argv) as integer
	set algorithmName to item 5 of argv
	set appLocation to (POSIX file appPath) as alias
	set documentFile to POSIX file documentPath
	set targetDocument to missing value

	tell application appLocation
		try
			set targetDocument to open documentFile
			if algorithmName is "bilinear" then
				resize image targetDocument width targetWidth height targetHeight algorithm bilinear
			else if algorithmName is "nearest" then
				resize image targetDocument width targetWidth height targetHeight algorithm nearest
			else if algorithmName is "ml super resolution" then
				resize image targetDocument width targetWidth height targetHeight algorithm ml super resolution
			else
				resize image targetDocument width targetWidth height targetHeight algorithm lanczos
			end if
			save targetDocument
			set resultWidth to width of targetDocument
			set resultHeight to height of targetDocument
			close targetDocument saving no
			return (resultWidth as text) & tab & (resultHeight as text)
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
